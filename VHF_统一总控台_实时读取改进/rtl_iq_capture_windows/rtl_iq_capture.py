# -*- coding: utf-8 -*-
"""
Cross-platform RTL-SDR IQ capture through librtlsdr.

The overall workflow intentionally stays close to the existing Windows tool:
configure the RTL source, read cu8 IQ, write .iq.part first, then rename to
.iq, and emit JSON metadata plus capture_log.csv for downstream watchers.
"""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import csv
import ctypes
import ctypes.util
import json
import os
import platform
import shutil
import sys
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Sequence


DEFAULT_DLL_NAMES = (
    "rtlsdr.dll",
    "librtlsdr.dll",
)
DEFAULT_SO_NAMES = (
    "librtlsdr.so",
    "librtlsdr.so.0",
)
DEFAULT_OUT_DIR = "iq_output"
DLL_SEARCH_HANDLES: list[object] = []


class RtlSdrError(RuntimeError):
    pass


def explain_rtlsdr_error(code: int) -> str:
    explanations = {
        -1: "I/O error; the dongle may be disconnected or unavailable",
        -2: "invalid parameter",
        -3: "access denied; on Windows this usually means the WinUSB/Zadig driver is missing, the device is occupied, or permissions are blocked",
        -4: "device not found",
        -5: "entity not found",
        -6: "resource busy; close SDR++/SDR#/rtl_sdr/other capture programs and try again",
        -7: "operation timed out",
        -8: "overflow",
        -9: "pipe error",
        -12: "not supported by this device/library",
    }
    return explanations.get(code, "unknown RTL-SDR/libusb error")


def format_rtlsdr_error(action: str, code: int) -> str:
    return f"{action} failed, rtlsdr returned {code} ({explain_rtlsdr_error(code)})"


class CaptureInterrupted(KeyboardInterrupt):
    """Raised when the user aborts capture and callers should stop looping."""


@dataclass(frozen=True)
class CaptureConfig:
    dll: str
    device_index: int
    profile_name: str
    band_mode: str
    center_freq_hz: int
    sample_rate_hz: int
    gain: str
    ppm: int
    duration_sec: float
    out_dir: str
    prefix: str
    chunk_bytes: int
    bias_tee: bool
    direct_sampling: int
    offset_tuning: bool
    rtl_agc: bool
    tuner_bandwidth_hz: int
    repeat: int
    interval_sec: float
    overwrite: bool
    segment_seconds: float
    band_name: str = ""
    band_window_index: int = 0
    band_window_count: int = 0
    band_total_time_sec: float = 0.0
    band_sample_time_sec: float = 0.0
    band_start_freq_hz: int = 0
    band_end_freq_hz: int = 0
    band_label: str = ""


@dataclass(frozen=True)
class CaptureResult:
    status: str
    iq_path: Path
    part_path: Path
    meta_path: Path
    bytes_written: int
    expected_bytes: int | None
    start_time: float
    end_time: float
    message: str
    success: bool


class RtlSdrLibrary:
    def __init__(self, dll_path: str) -> None:
        self.dll_path = _normalize_library_path(dll_path)
        prepare_windows_dll_search(Path(self.dll_path).parent)
        self.lib = ctypes.CDLL(self.dll_path)
        self._bind_required()
        self._bind_optional()

    def _bind_required(self) -> None:
        c_uint = ctypes.c_uint32
        c_int = ctypes.c_int
        c_char_p = ctypes.c_char_p
        dev_p = ctypes.c_void_p

        self.lib.rtlsdr_get_device_count.argtypes = []
        self.lib.rtlsdr_get_device_count.restype = c_uint

        self.lib.rtlsdr_get_device_name.argtypes = [c_uint]
        self.lib.rtlsdr_get_device_name.restype = c_char_p

        self.lib.rtlsdr_open.argtypes = [ctypes.POINTER(dev_p), c_uint]
        self.lib.rtlsdr_open.restype = c_int

        self.lib.rtlsdr_close.argtypes = [dev_p]
        self.lib.rtlsdr_close.restype = c_int

        self.lib.rtlsdr_set_center_freq.argtypes = [dev_p, c_uint]
        self.lib.rtlsdr_set_center_freq.restype = c_int

        self.lib.rtlsdr_set_sample_rate.argtypes = [dev_p, c_uint]
        self.lib.rtlsdr_set_sample_rate.restype = c_int

        self.lib.rtlsdr_set_freq_correction.argtypes = [dev_p, c_int]
        self.lib.rtlsdr_set_freq_correction.restype = c_int

        self.lib.rtlsdr_set_tuner_gain_mode.argtypes = [dev_p, c_int]
        self.lib.rtlsdr_set_tuner_gain_mode.restype = c_int

        self.lib.rtlsdr_set_tuner_gain.argtypes = [dev_p, c_int]
        self.lib.rtlsdr_set_tuner_gain.restype = c_int

        self.lib.rtlsdr_get_tuner_gains.argtypes = [dev_p, ctypes.POINTER(c_int)]
        self.lib.rtlsdr_get_tuner_gains.restype = c_int

        self.lib.rtlsdr_reset_buffer.argtypes = [dev_p]
        self.lib.rtlsdr_reset_buffer.restype = c_int

        self.lib.rtlsdr_read_sync.argtypes = [
            dev_p,
            ctypes.c_void_p,
            c_int,
            ctypes.POINTER(c_int),
        ]
        self.lib.rtlsdr_read_sync.restype = c_int

    def _bind_optional(self) -> None:
        self.set_bias_tee = getattr(self.lib, "rtlsdr_set_bias_tee", None)
        if self.set_bias_tee is not None:
            self.set_bias_tee.argtypes = [ctypes.c_void_p, ctypes.c_int]
            self.set_bias_tee.restype = ctypes.c_int

        self.set_direct_sampling = getattr(self.lib, "rtlsdr_set_direct_sampling", None)
        if self.set_direct_sampling is not None:
            self.set_direct_sampling.argtypes = [ctypes.c_void_p, ctypes.c_int]
            self.set_direct_sampling.restype = ctypes.c_int

        self.set_offset_tuning = getattr(self.lib, "rtlsdr_set_offset_tuning", None)
        if self.set_offset_tuning is not None:
            self.set_offset_tuning.argtypes = [ctypes.c_void_p, ctypes.c_int]
            self.set_offset_tuning.restype = ctypes.c_int

        self.set_agc_mode = getattr(self.lib, "rtlsdr_set_agc_mode", None)
        if self.set_agc_mode is not None:
            self.set_agc_mode.argtypes = [ctypes.c_void_p, ctypes.c_int]
            self.set_agc_mode.restype = ctypes.c_int

        self.set_tuner_bandwidth = getattr(self.lib, "rtlsdr_set_tuner_bandwidth", None)
        if self.set_tuner_bandwidth is not None:
            self.set_tuner_bandwidth.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            self.set_tuner_bandwidth.restype = ctypes.c_int

        self.get_usb_strings = getattr(self.lib, "rtlsdr_get_device_usb_strings", None)
        if self.get_usb_strings is not None:
            self.get_usb_strings.argtypes = [
                ctypes.c_uint32,
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_char_p,
            ]
            self.get_usb_strings.restype = ctypes.c_int

    def check(self, code: int, action: str) -> None:
        if code < 0:
            raise RtlSdrError(format_rtlsdr_error(action, code))

    def device_count(self) -> int:
        return int(self.lib.rtlsdr_get_device_count())

    def device_name(self, index: int) -> str:
        raw = self.lib.rtlsdr_get_device_name(index)
        if not raw:
            return f"RTL-SDR #{index}"
        return raw.decode("utf-8", errors="replace")

    def device_label(self, index: int) -> str:
        name = self.device_name(index)
        if self.get_usb_strings is None:
            return name

        vendor = ctypes.create_string_buffer(256)
        product = ctypes.create_string_buffer(256)
        serial = ctypes.create_string_buffer(256)
        err = self.get_usb_strings(index, vendor, product, serial)
        if err < 0:
            return name

        ven = vendor.value.decode("utf-8", errors="replace")
        prod = product.value.decode("utf-8", errors="replace")
        sn = serial.value.decode("utf-8", errors="replace") or "No Serial"
        if ven and prod:
            return f"{ven} {prod} [{sn}]"
        return f"{name} [{sn}]"

    def open(self, index: int) -> "RtlSdrDevice":
        dev = ctypes.c_void_p()
        self.check(self.lib.rtlsdr_open(ctypes.byref(dev), index), f"open device {index}")
        return RtlSdrDevice(self, dev)


class RtlSdrDevice:
    def __init__(self, api: RtlSdrLibrary, dev: ctypes.c_void_p) -> None:
        self.api = api
        self.dev = dev
        self.closed = False

    def close(self) -> None:
        if not self.closed:
            self.api.lib.rtlsdr_close(self.dev)
            self.closed = True

    def __enter__(self) -> "RtlSdrDevice":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[no-untyped-def]
        self.close()

    def configure(self, cfg: CaptureConfig) -> None:
        api = self.api

        # Keep the common SDR++ / librtlsdr ordering for predictability.
        api.check(api.lib.rtlsdr_set_sample_rate(self.dev, cfg.sample_rate_hz), "set sample rate")
        api.check(api.lib.rtlsdr_set_center_freq(self.dev, cfg.center_freq_hz), "set center frequency")

        if cfg.ppm != 0:
            warn_if_failed(api.lib.rtlsdr_set_freq_correction(self.dev, cfg.ppm), "set ppm correction")

        if api.set_tuner_bandwidth is not None:
            warn_if_failed(api.set_tuner_bandwidth(self.dev, cfg.tuner_bandwidth_hz), "set tuner bandwidth")
        elif cfg.tuner_bandwidth_hz:
            print("Warning: this librtlsdr does not support tuner bandwidth control", file=sys.stderr)

        if cfg.direct_sampling:
            if api.set_direct_sampling is None:
                raise RtlSdrError("rtlsdr_set_direct_sampling is not available in this RTL-SDR library")
            api.check(api.set_direct_sampling(self.dev, cfg.direct_sampling), "set direct sampling")

        if cfg.bias_tee:
            if api.set_bias_tee is None:
                raise RtlSdrError("rtlsdr_set_bias_tee is not available in this RTL-SDR library")
            warn_if_failed(api.set_bias_tee(self.dev, 1), "enable bias tee")

        if api.set_agc_mode is not None:
            warn_if_failed(api.set_agc_mode(self.dev, 1 if cfg.rtl_agc else 0), "set RTL AGC")
        elif cfg.rtl_agc:
            print("Warning: this librtlsdr does not support RTL AGC control", file=sys.stderr)

        if cfg.gain == "auto":
            api.check(api.lib.rtlsdr_set_tuner_gain_mode(self.dev, 0), "enable automatic gain")
        else:
            gain_tenths = nearest_supported_gain_tenths(self, float(cfg.gain) * 10.0)
            api.check(api.lib.rtlsdr_set_tuner_gain_mode(self.dev, 1), "enable manual gain")
            api.check(api.lib.rtlsdr_set_tuner_gain(self.dev, gain_tenths), f"set gain {gain_tenths / 10:.1f} dB")

        if cfg.offset_tuning:
            if api.set_offset_tuning is None:
                raise RtlSdrError("rtlsdr_set_offset_tuning is not available in this RTL-SDR library")
            warn_if_failed(api.set_offset_tuning(self.dev, 1), "set offset tuning")

        api.check(api.lib.rtlsdr_reset_buffer(self.dev), "reset buffer")

    def read_sync(self, size: int) -> bytes:
        buf = ctypes.create_string_buffer(size)
        n_read = ctypes.c_int(0)
        code = self.api.lib.rtlsdr_read_sync(self.dev, buf, size, ctypes.byref(n_read))
        self.api.check(code, "read samples")
        return bytes(buf.raw[: n_read.value])

    def supported_gains_tenths(self) -> list[int]:
        count = self.api.lib.rtlsdr_get_tuner_gains(self.dev, None)
        if count <= 0:
            return []
        arr = (ctypes.c_int * count)()
        actual = self.api.lib.rtlsdr_get_tuner_gains(self.dev, arr)
        if actual <= 0:
            return []
        return [int(arr[i]) for i in range(actual)]


def parse_hz(value: str) -> int:
    text = str(value).strip().lower().replace("_", "").replace(",", "")
    multipliers = {
        "hz": 1,
        "khz": 1_000,
        "k": 1_000,
        "mhz": 1_000_000,
        "m": 1_000_000,
        "ghz": 1_000_000_000,
        "g": 1_000_000_000,
    }
    for suffix, multiplier in sorted(multipliers.items(), key=lambda item: -len(item[0])):
        if text.endswith(suffix):
            return int(float(text[: -len(suffix)]) * multiplier)
    return int(float(text))


def parse_gain(value: str) -> str:
    text = str(value).strip().lower()
    if text in {"auto", "automatic"}:
        return "auto"
    return f"{float(text):g}"


def platform_name() -> str:
    return "Windows" if platform.system().lower().startswith("win") else "Linux"


def prepare_windows_dll_search(base_dir: Path) -> None:
    if os.name != "nt":
        return

    search_dirs = [base_dir]
    path_value = os.environ.get("PATH", "")
    if str(base_dir) not in path_value.split(os.pathsep):
        os.environ["PATH"] = str(base_dir) + os.pathsep + path_value if path_value else str(base_dir)

    add_dll_directory = getattr(os, "add_dll_directory", None)
    if add_dll_directory is None:
        return

    for directory in search_dirs:
        try:
            DLL_SEARCH_HANDLES.append(add_dll_directory(str(directory)))
        except OSError:
            continue


def _normalize_library_path(value: str) -> str:
    path = Path(value)
    if path.exists():
        return str(path.resolve())
    return value


def candidate_library_paths(preferred: str | None) -> list[str]:
    system = platform.system().lower()
    candidates: list[str] = []

    def add(value: str | None) -> None:
        if value and value not in candidates:
            candidates.append(value)

    if preferred:
        add(preferred)
        preferred_path = Path(preferred)
        if not preferred_path.is_absolute():
            search_bases = [Path(__file__).resolve().parent, Path.cwd()]
            if system.startswith("win"):
                search_bases.append(Path(r"C:\rtl-sdr"))
            for base in search_bases:
                add(str(base / preferred))
        add(shutil.which(preferred))
        return candidates

    if system.startswith("win"):
        for name in DEFAULT_DLL_NAMES:
            add(name)
            add(shutil.which(name))
        for base in (Path(__file__).resolve().parent, Path.cwd(), Path(r"C:\rtl-sdr")):
            for name in DEFAULT_DLL_NAMES:
                add(str(base / name))
    else:
        add(ctypes.util.find_library("rtlsdr"))
        for name in DEFAULT_SO_NAMES:
            add(name)
        for so_path in (
            "/usr/lib/x86_64-linux-gnu/librtlsdr.so",
            "/usr/lib/aarch64-linux-gnu/librtlsdr.so",
            "/usr/local/lib/librtlsdr.so",
        ):
            add(so_path)
    return candidates


def load_rtlsdr_library(dll_path: str | None = None) -> str:
    errors: list[str] = []
    for candidate in candidate_library_paths(dll_path):
        try:
            RtlSdrLibrary(candidate)
            return candidate
        except OSError as exc:
            errors.append(f"{candidate}: {exc}")

    if platform.system().lower().startswith("win"):
        hint = (
            "Cannot load RTL-SDR library on Windows. Put rtlsdr.dll, libusb-1.0.dll, and pthreadVC2.dll "
            "beside this script, in PATH, or under C:\\rtl-sdr."
        )
    else:
        hint = (
            "Cannot load RTL-SDR library on Linux. Install it first, for example:\n"
            "sudo apt install rtl-sdr librtlsdr-dev"
        )
    detail = "\n".join(errors[-8:]) if errors else "No library candidates were found."
    raise OSError(f"{hint}\nTried:\n{detail}")


def warn_if_failed(code: int, action: str) -> None:
    if code < 0:
        print(f"Warning: {action} failed, rtlsdr returned {code}", file=sys.stderr)


def nearest_supported_gain_tenths(dev: RtlSdrDevice, requested: float) -> int:
    gains = dev.supported_gains_tenths()
    if not gains:
        return int(round(requested))
    return min(gains, key=lambda item: abs(item - requested))


def list_devices(api: RtlSdrLibrary) -> int:
    count = api.device_count()
    print(f"Device count: {count}")
    for index in range(count):
        print(f"[{index}] {api.device_label(index)}")
    if count <= 0:
        if platform.system().lower().startswith("win"):
            print("No RTL-SDR device found. Check Zadig/WinUSB driver and USB connection.", file=sys.stderr)
        else:
            print(
                "No RTL-SDR device found. Check USB passthrough into the VM, then try lsusb and rtl_test.",
                file=sys.stderr,
            )
    return 0 if count > 0 else 1


def list_gains(api: RtlSdrLibrary, device_index: int) -> int:
    try:
        with api.open(device_index) as dev:
            gains = dev.supported_gains_tenths()
    except RtlSdrError as exc:
        print(f"Cannot list gains for device {device_index}: {exc}", file=sys.stderr)
        if platform.system().lower().startswith("win"):
            print("Tips: close any running capture/SDR software, then check list_devices.bat and Zadig WinUSB driver.", file=sys.stderr)
        return 1
    if not gains:
        print("No gain table returned by this tuner/library.")
        return 1
    print("Supported tuner gains:")
    print(", ".join(f"{gain / 10:.1f} dB" for gain in gains))
    return 0


def sanitize_label(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(value).strip())
    return cleaned.strip("_")


def build_output_paths(cfg: CaptureConfig) -> tuple[Path, Path, Path, Path]:
    out_dir = Path(cfg.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    gain_label = cfg.gain.replace(".", "p")
    profile_label = f"{sanitize_label(cfg.profile_name)}_" if cfg.profile_name else ""
    base = f"{cfg.prefix}_{profile_label}fc{cfg.center_freq_hz}_fs{cfg.sample_rate_hz}_g{gain_label}_ppm{cfg.ppm}_{stamp}"
    iq_path = out_dir / f"{base}.iq"
    part_path = out_dir / f"{base}.iq.part"
    meta_path = out_dir / f"{base}.json"
    log_path = out_dir / "capture_log.csv"
    return iq_path, part_path, meta_path, log_path


def build_segment_paths(iq_path: Path, segment_index: int) -> tuple[Path, Path, Path]:
    stem = f"{iq_path.stem}_seg{segment_index:06d}"
    segment_iq = iq_path.with_name(f"{stem}.iq")
    return segment_iq, segment_iq.with_suffix(".iq.part"), segment_iq.with_suffix(".json")


def should_use_linux_warmup() -> bool:
    return platform.system().lower().startswith("linux")


def append_log(log_path: Path, row: dict[str, object]) -> None:
    fieldnames = [
        "time",
        "status",
        "iq_file",
        "bytes",
        "center_freq_hz",
        "sample_rate_hz",
        "duration_sec",
        "profile_name",
        "gain",
        "ppm",
        "device_index",
        "message",
    ]
    exists = log_path.exists()
    with log_path.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        if not exists:
            writer.writeheader()
        writer.writerow({name: row.get(name, "") for name in fieldnames})


def make_log_row(cfg: CaptureConfig, status: str, iq_path: Path, size: int, message: str) -> dict[str, object]:
    return {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "status": status,
        "iq_file": str(iq_path),
        "bytes": size,
        "center_freq_hz": cfg.center_freq_hz,
        "sample_rate_hz": cfg.sample_rate_hz,
        "duration_sec": cfg.duration_sec,
        "profile_name": cfg.profile_name,
        "gain": cfg.gain,
        "ppm": cfg.ppm,
        "device_index": cfg.device_index,
        "message": message,
    }


def write_metadata(meta_path: Path, cfg: CaptureConfig, result: CaptureResult) -> None:
    payload = {
        "iq_file": str(result.iq_path),
        "format": "cu8",
        "i_q_order": "IQ",
        "iq_interleaving": "IQIQ",
        "sample_bytes": 2,
        "band_mode": cfg.band_mode,
        "center_freq_hz": cfg.center_freq_hz,
        "sample_rate_hz": cfg.sample_rate_hz,
        "gain": cfg.gain,
        "ppm": cfg.ppm,
        "duration_sec": cfg.duration_sec,
        "expected_bytes": result.expected_bytes,
        "actual_bytes": result.bytes_written,
        "size_bytes": result.bytes_written,
        "elapsed_sec": max(0.0, result.end_time - result.start_time),
        "platform": platform_name(),
        "library_path": cfg.dll,
        "profile_name": cfg.profile_name,
        "band_name": cfg.band_name,
        "band_window_index": cfg.band_window_index,
        "band_window_count": cfg.band_window_count,
        "band_total_time_sec": cfg.band_total_time_sec,
        "band_sample_time_sec": cfg.band_sample_time_sec,
        "band_start_freq_hz": cfg.band_start_freq_hz,
        "band_end_freq_hz": cfg.band_end_freq_hz,
        "band_label": cfg.band_label,
        "start_time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(result.start_time)),
        "end_time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(result.end_time)),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(result.end_time)),
        "success": result.success,
        "status": result.status,
        "message": result.message,
        "config": asdict(cfg),
    }
    meta_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def publish_capture_file(
    cfg: CaptureConfig,
    iq_path: Path,
    part_path: Path,
    meta_path: Path,
    log_path: Path,
    bytes_written: int,
    expected_bytes: int | None,
    started: float,
    ended: float,
    message: str,
) -> None:
    os.replace(part_path, iq_path)
    result = CaptureResult(
        status="OK",
        iq_path=iq_path,
        part_path=part_path,
        meta_path=meta_path,
        bytes_written=bytes_written,
        expected_bytes=expected_bytes,
        start_time=started,
        end_time=ended,
        message=message,
        success=True,
    )
    write_metadata(meta_path, cfg, result)
    append_log(log_path, make_log_row(cfg, "OK", iq_path, bytes_written, message))
    print(f"Saved: {iq_path}")
    print(f"Metadata: {meta_path}")
    print(message)


def capture_once(
    api: RtlSdrLibrary,
    cfg: CaptureConfig,
    opened_dev: RtlSdrDevice | None = None,
    warmup: bool = True,
) -> bool:
    iq_path, part_path, meta_path, log_path = build_output_paths(cfg)
    if iq_path.exists() and not cfg.overwrite:
        print(f"Output already exists, use --overwrite: {iq_path}", file=sys.stderr)
        return False
    if part_path.exists():
        part_path.unlink()

    # cu8 means each IQ sample occupies 2 bytes: I(uint8), Q(uint8).
    expected_bytes = int(round(cfg.sample_rate_hz * cfg.duration_sec * 2)) if cfg.duration_sec > 0 else None
    segment_bytes = 0
    if cfg.segment_seconds > 0:
        segment_bytes = max(2, int(round(cfg.sample_rate_hz * cfg.segment_seconds * 2)))
        if segment_bytes % 2:
            segment_bytes += 1
    written = 0
    published_files = 0
    started = time.time()
    print("=" * 72)
    print("Starting direct RTL-SDR capture")
    print(f"Library: {cfg.dll}")
    print(f"Platform: {platform_name()}")
    print(f"Device: {cfg.device_index}")
    print(f"Center: {cfg.center_freq_hz} Hz")
    print(f"Sample rate: {cfg.sample_rate_hz} Sa/s")
    print(f"Gain: {cfg.gain}")
    print(f"Output: {iq_path}")
    if segment_bytes:
        print(f"Realtime segment mode: {cfg.segment_seconds:g}s per .iq file")

    device_context = nullcontext(opened_dev) if opened_dev is not None else api.open(cfg.device_index)

    try:
        with device_context as dev:
            dev.configure(cfg)
            if warmup and should_use_linux_warmup():
                # Linux / VM environments sometimes need a short settle period
                # before synchronous reads return stable IQ instead of empty data.
                time.sleep(0.25)
                warmup_size = max(16384, min(cfg.chunk_bytes, 262144))
                for _ in range(2):
                    dev.read_sync(warmup_size)
                api.check(api.lib.rtlsdr_reset_buffer(dev.dev), "reset buffer after warmup")
            if segment_bytes:
                segment_index = 1
                segment_iq_path, segment_part_path, segment_meta_path = build_segment_paths(iq_path, segment_index)
                if segment_part_path.exists():
                    segment_part_path.unlink()
                segment_start = time.time()
                segment_written = 0
                fh = segment_part_path.open("wb")
            else:
                fh = part_path.open("wb")
                segment_iq_path = iq_path
                segment_part_path = part_path
                segment_meta_path = meta_path
                segment_start = started
                segment_written = 0

            with fh:
                while expected_bytes is None or written < expected_bytes:
                    want = cfg.chunk_bytes
                    if expected_bytes is not None:
                        want = min(want, expected_bytes - written)
                    if want <= 0:
                        break
                    data = dev.read_sync(want)
                    if not data:
                        raise RtlSdrError("read returned no data")
                    offset = 0
                    while offset < len(data):
                        if segment_bytes:
                            room = segment_bytes - segment_written
                            piece = data[offset:offset + room]
                        else:
                            piece = data[offset:]
                        fh.write(piece)
                        offset += len(piece)
                        written += len(piece)
                        segment_written += len(piece)

                        if segment_bytes and segment_written >= segment_bytes:
                            fh.close()
                            segment_end = time.time()
                            segment_cfg = replace(
                                cfg,
                                duration_sec=segment_written / (cfg.sample_rate_hz * 2),
                            )
                            publish_capture_file(
                                cfg=segment_cfg,
                                iq_path=segment_iq_path,
                                part_path=segment_part_path,
                                meta_path=segment_meta_path,
                                log_path=log_path,
                                bytes_written=segment_written,
                                expected_bytes=segment_bytes,
                                started=segment_start,
                                ended=segment_end,
                                message=f"segment {segment_index}, {segment_written} bytes",
                            )
                            published_files += 1
                            segment_index += 1
                            segment_iq_path, segment_part_path, segment_meta_path = build_segment_paths(iq_path, segment_index)
                            if segment_part_path.exists():
                                segment_part_path.unlink()
                            segment_start = time.time()
                            segment_written = 0
                            fh = segment_part_path.open("wb")
                if segment_bytes and not fh.closed:
                    fh.flush()
                    fh.close()
    except KeyboardInterrupt as exc:
        ended = time.time()
        message = "interrupted by user; keeping partial .iq.part file"
        interrupted_path = segment_iq_path if segment_bytes else iq_path
        interrupted_part_path = segment_part_path if segment_bytes else part_path
        interrupted_meta_path = segment_meta_path if segment_bytes else meta_path
        append_log(log_path, make_log_row(cfg, "INTERRUPTED", interrupted_path, written, message))
        if interrupted_part_path.exists() and interrupted_part_path.stat().st_size > 0:
            result = CaptureResult(
                status="INTERRUPTED",
                iq_path=interrupted_path,
                part_path=interrupted_part_path,
                meta_path=interrupted_meta_path,
                bytes_written=interrupted_part_path.stat().st_size,
                expected_bytes=expected_bytes,
                start_time=started,
                end_time=ended,
                message=message,
                success=False,
            )
            write_metadata(interrupted_meta_path, cfg, result)
        print("Interrupted by user; partial capture kept as .iq.part.", file=sys.stderr)
        raise CaptureInterrupted() from exc
    except Exception as exc:
        append_log(log_path, make_log_row(cfg, "ERROR", iq_path, written, str(exc)))
        print(f"Capture failed: {exc}", file=sys.stderr)
        return False

    ended = time.time()
    if segment_bytes:
        if segment_part_path.exists() and segment_part_path.stat().st_size > 0:
            final_size = segment_part_path.stat().st_size
            segment_cfg = replace(cfg, duration_sec=final_size / (cfg.sample_rate_hz * 2))
            publish_capture_file(
                cfg=segment_cfg,
                iq_path=segment_iq_path,
                part_path=segment_part_path,
                meta_path=segment_meta_path,
                log_path=log_path,
                bytes_written=final_size,
                expected_bytes=None,
                started=segment_start,
                ended=ended,
                message=f"final segment {published_files + 1}, {final_size} bytes",
            )
            published_files += 1
        elif segment_part_path.exists():
            segment_part_path.unlink()
        if published_files <= 0:
            message = f"empty or missing segmented output from base: {iq_path}"
            append_log(log_path, make_log_row(cfg, "ERROR", iq_path, 0, message))
            print(message, file=sys.stderr)
            return False
        message = f"ok, published {published_files} segment file(s), elapsed={max(0.0, ended - started):.2f}s"
        print(message)
        return True

    if not part_path.exists() or part_path.stat().st_size <= 0:
        message = f"empty or missing output: {part_path}"
        append_log(log_path, make_log_row(cfg, "ERROR", iq_path, 0, message))
        print(message, file=sys.stderr)
        return False

    # Publish atomically: write to .part first, then rename to final .iq.
    size = part_path.stat().st_size
    elapsed = max(0.0, ended - started)
    message = f"ok, {size} bytes, elapsed={elapsed:.2f}s"
    publish_capture_file(cfg, iq_path, part_path, meta_path, log_path, size, expected_bytes, started, ended, message)
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Capture RTL-SDR IQ on Windows or Linux directly through librtlsdr.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--dll", default="", help="Path to rtlsdr.dll/librtlsdr.dll/librtlsdr.so; empty searches common platform paths")
    parser.add_argument("--list-devices", action="store_true")
    parser.add_argument("--list-gains", action="store_true")
    parser.add_argument("-d", "--device-index", type=int, default=0)
    parser.add_argument("--profile-name", default="", help="Optional label added to output filename/metadata")
    parser.add_argument("-f", "--center-freq", default="120.4M", help="Center frequency, e.g. 120400000 or 120.4M")
    parser.add_argument("-s", "--sample-rate", default="2048000", help="Sample rate, e.g. 2048000 or 2.048M")
    parser.add_argument("-g", "--gain", default="30", help="Gain in dB or auto")
    parser.add_argument("-p", "--ppm", type=int, default=0)
    parser.add_argument("-t", "--duration-sec", type=float, default=10.0, help="0 means run until Ctrl+C")
    parser.add_argument("-o", "--out-dir", default=DEFAULT_OUT_DIR)
    parser.add_argument("--prefix", default="iq")
    parser.add_argument("--chunk-bytes", type=int, default=262144, help="Synchronous read block size")
    parser.add_argument("--bias-tee", action="store_true", help="Requires a library exporting rtlsdr_set_bias_tee")
    parser.add_argument("--direct-sampling", type=int, choices=[0, 1, 2], default=0, help="0 off, 1 I-ADC, 2 Q-ADC")
    parser.add_argument("--offset-tuning", action="store_true")
    parser.add_argument("--rtl-agc", action="store_true", help="Enable RTL2832 AGC, same switch exposed by SDR++")
    parser.add_argument("--tuner-bandwidth", default="0", help="0 means automatic tuner bandwidth")
    parser.add_argument("--repeat", type=int, default=1, help="Number of captures; 0 means forever")
    parser.add_argument("--interval-sec", type=float, default=0.0, help="Sleep between repeated captures")
    parser.add_argument("--segment-seconds", type=float, default=0.0, help="Publish rolling .iq segments while capturing; 0 keeps one file per capture")
    parser.add_argument("--plan-file", default="", help="JSON plan file for multi-profile round-robin capture")
    parser.add_argument("--overwrite", action="store_true")
    return parser


def build_config_from_args(args: argparse.Namespace, dll: str) -> CaptureConfig:
    return CaptureConfig(
        dll=dll,
        device_index=args.device_index,
        profile_name=sanitize_label(args.profile_name),
        band_mode="",
        center_freq_hz=parse_hz(args.center_freq),
        sample_rate_hz=parse_hz(args.sample_rate),
        gain=parse_gain(args.gain),
        ppm=args.ppm,
        duration_sec=args.duration_sec,
        out_dir=args.out_dir,
        prefix=args.prefix,
        chunk_bytes=args.chunk_bytes,
        bias_tee=args.bias_tee,
        direct_sampling=args.direct_sampling,
        offset_tuning=args.offset_tuning,
        rtl_agc=args.rtl_agc,
        tuner_bandwidth_hz=parse_hz(args.tuner_bandwidth),
        repeat=args.repeat,
        interval_sec=args.interval_sec,
        overwrite=args.overwrite,
        segment_seconds=args.segment_seconds,
    )


def load_capture_plan(plan_file: str | Path, base_cfg: CaptureConfig) -> list[CaptureConfig]:
    path = Path(plan_file)
    payload = json.loads(path.read_text(encoding="utf-8"))
    entries = payload.get("profiles") if isinstance(payload, dict) else payload
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"Plan file must contain a non-empty list of profiles: {path}")

    configs: list[CaptureConfig] = []
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise ValueError(f"Profile #{index} in {path} is not an object")
        configs.append(_merge_profile(base_cfg, entry, index))
    return configs


def _merge_profile(base_cfg: CaptureConfig, entry: dict[str, Any], index: int) -> CaptureConfig:
    raw = asdict(base_cfg)
    alias_map = {
        "name": "profile_name",
        "profile": "profile_name",
        "center_freq": "center_freq_hz",
        "sample_rate": "sample_rate_hz",
        "duration": "duration_sec",
        "interval": "interval_sec",
        "tuner_bandwidth": "tuner_bandwidth_hz",
        "band_start_freq": "band_start_freq_hz",
        "band_end_freq": "band_end_freq_hz",
        "band_total_time": "band_total_time_sec",
        "band_sample_time": "band_sample_time_sec",
    }
    for key, value in entry.items():
        target = alias_map.get(str(key), str(key))
        if target not in raw:
            continue
        if target in {"center_freq_hz", "sample_rate_hz", "tuner_bandwidth_hz"}:
            raw[target] = parse_hz(str(value))
        elif target == "gain":
            raw[target] = parse_gain(str(value))
        elif target == "profile_name":
            raw[target] = sanitize_label(str(value))
        elif target in {"duration_sec", "interval_sec", "segment_seconds"}:
            raw[target] = float(value)
        elif target in {"device_index", "ppm", "chunk_bytes", "direct_sampling", "repeat"}:
            raw[target] = int(value)
        elif target in {"bias_tee", "offset_tuning", "rtl_agc", "overwrite"}:
            raw[target] = bool(value)
        else:
            raw[target] = value

    if not raw.get("profile_name"):
        raw["profile_name"] = f"profile{index}"
    raw["repeat"] = 1
    return CaptureConfig(**raw)


def run_capture_plan(api: RtlSdrLibrary, base_cfg: CaptureConfig, plan_file: str | Path) -> int:
    configs = load_capture_plan(plan_file, base_cfg)
    device_indexes = {cfg.device_index for cfg in configs}
    if len(device_indexes) != 1:
        raise RtlSdrError("Plan mode can reuse only one RTL-SDR device; all profiles must use the same device_index")

    cycle = 0
    ok_count = 0
    run_forever = base_cfg.repeat == 0
    total_cycles = base_cfg.repeat
    warmed_up = False

    with api.open(next(iter(device_indexes))) as dev:
        print("Plan mode: reusing one open RTL-SDR device across profiles")
        while run_forever or cycle < total_cycles:
            cycle += 1
            print(f"=== Capture cycle {cycle} ===")
            for idx, cfg in enumerate(configs):
                if capture_once(api, cfg, opened_dev=dev, warmup=not warmed_up):
                    ok_count += 1
                warmed_up = True
                if idx < len(configs) - 1:
                    time.sleep(max(0.0, cfg.interval_sec))
            if run_forever or cycle < total_cycles:
                time.sleep(max(0.0, base_cfg.interval_sec))

    expected = ok_count if run_forever else total_cycles * len(configs)
    return 0 if run_forever or ok_count == expected else 1


def run_capture_loop(api: RtlSdrLibrary, cfg: CaptureConfig) -> int:
    count = 0
    ok_count = 0
    while cfg.repeat == 0 or count < cfg.repeat:
        count += 1
        if capture_once(api, cfg):
            ok_count += 1
        if cfg.repeat == 0 or count < cfg.repeat:
            time.sleep(max(0.0, cfg.interval_sec))
    return 0 if ok_count == count else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        dll = load_rtlsdr_library(args.dll or None)
    except OSError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    try:
        api = RtlSdrLibrary(dll)
    except OSError as exc:
        print(f"Cannot load RTL-SDR library: {dll}", file=sys.stderr)
        print(str(exc), file=sys.stderr)
        return 2

    if args.list_devices:
        return list_devices(api)
    if args.list_gains:
        return list_gains(api, args.device_index)

    cfg = build_config_from_args(args, dll)
    try:
        if args.plan_file:
            return run_capture_plan(api, cfg, args.plan_file)
        return run_capture_loop(api, cfg)
    except RtlSdrError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except CaptureInterrupted:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

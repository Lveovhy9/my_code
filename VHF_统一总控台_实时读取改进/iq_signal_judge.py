# -*- coding: utf-8 -*-
"""
Judge whether an rtl_sdr cu8 IQ file contains a real signal.

The IQ format matches 1.py:
    I(uint8), Q(uint8), I(uint8), Q(uint8) ...

Default behavior is report-only. Use --move-no-signal to move files that look
empty/noisy into another directory, or --delete-no-signal to delete them.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import shutil
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

import numpy as np


DEFAULT_IQ_FILE = r"\\192.168.88.100\airband\iq\iq_fc120400000_fs2048000_20260603_111029.iq"
DEFAULT_SAMPLE_RATE = 2_048_000
DEFAULT_CENTER_FREQ = 120_400_000
FILENAME_RF_PATTERNS = [
    re.compile(r"fc(?P<center>\d+)_fs(?P<sample>\d+)", re.IGNORECASE),
    re.compile(r"cf(?P<center>\d+)_sr(?P<sample>\d+)", re.IGNORECASE),
]
FILENAME_MHZ_PREFIX_PATTERN = re.compile(
    r"(?P<center>\d+(?:\.\d+)?)M_(?P<sample>\d+(?:\.\d+)?)M_(?P<bw>\d+(?:\.\d+)?)M_",
    re.IGNORECASE,
)
HEADER_LEN = 100
HEADER_OFFSET_FC = 8
HEADER_OFFSET_BW = 16
HEADER_OFFSET_FS = 20

# =========================
# Threshold configuration
# =========================
# A frame is considered to contain signal when its spectrum peak is this many
# dB above the median noise floor.
PEAK_THRESHOLD_DB = 12.0

# Keep the file when a very strong narrow peak exceeds the noise floor by this
# many dB, even if the occupied bandwidth is small.
STRONG_PEAK_THRESHOLD_DB = 20.0

# Minimum ratio of time frames that must contain signal before the IQ file is
# considered worth keeping.
MIN_SIGNAL_FRAME_RATIO = 0.05

# Minimum average ratio of FFT bins above threshold. This helps reject files
# that only have tiny one-bin noise spikes.
MIN_OCCUPIED_BIN_RATIO = 0.0008

# A detected frequency is written to the CSV table only if it appears in at
# least this ratio of frames.
MIN_FREQUENCY_FRAME_RATIO = 0.02

# Maximum number of detected frequencies to write for each IQ file.
MAX_DETECTED_FREQS = 8

# Ignore bins around DC and FFT edges to reduce false detections.
DC_GUARD_BINS = 5
EDGE_GUARD_BINS = 8

# Absolute frequencies to ignore because they are known DC/spurious artifacts.
# These frequencies will not count toward KEEP/NO_SIGNAL and will not be
# written to the CSV frequency table.
IGNORE_FREQS_HZ = [
    120_000_000,
    120_635_000,
    120_800_000,
]
IGNORE_FREQ_TOLERANCE_HZ = 50_000


@dataclass
class SignalMetrics:
    frames: int
    duration_sec: float
    median_noise_db: float
    median_peak_margin_db: float
    max_peak_margin_db: float
    signal_frame_ratio: float
    occupied_bin_ratio: float
    strongest_freq_hz: float
    strongest_freq_mhz: float
    keep: bool
    detected_freqs: List["DetectedFrequency"]


@dataclass
class DetectedFrequency:
    freq_hz: float
    freq_mhz: float
    offset_hz: float
    bin_index: int
    frame_ratio: float
    peak_db: float
    mean_margin_db: float


def parse_args():
    parser = argparse.ArgumentParser(
        description="Judge rtl_sdr cu8 IQ files and decide whether to keep them."
    )
    parser.add_argument("--input", default=DEFAULT_IQ_FILE, help="IQ file or directory")
    parser.add_argument("--sample-rate", type=float, default=DEFAULT_SAMPLE_RATE, help="IQ sample rate in Hz")
    parser.add_argument("--center-freq", type=float, default=DEFAULT_CENTER_FREQ, help="Center frequency in Hz")
    parser.add_argument("--max-seconds", type=float, default=10.0, help="Analyze only this many seconds; 0 means full file")
    parser.add_argument("--fft-size", type=int, default=4096, help="FFT size")
    parser.add_argument("--hop-size", type=int, default=2048, help="FFT hop size")
    parser.add_argument("--dc-guard-bins", type=int, default=DC_GUARD_BINS, help="Ignore this many bins around DC")
    parser.add_argument("--edge-guard-bins", type=int, default=EDGE_GUARD_BINS, help="Ignore this many bins at both FFT edges")
    parser.add_argument("--peak-threshold-db", type=float, default=PEAK_THRESHOLD_DB, help="Frame peak must exceed noise floor by this dB")
    parser.add_argument("--strong-peak-threshold-db", type=float, default=STRONG_PEAK_THRESHOLD_DB, help="Keep if any peak exceeds noise floor by this dB")
    parser.add_argument("--min-signal-frame-ratio", type=float, default=MIN_SIGNAL_FRAME_RATIO, help="Minimum ratio of frames with signal")
    parser.add_argument("--min-occupied-bin-ratio", type=float, default=MIN_OCCUPIED_BIN_RATIO, help="Minimum average occupied-bin ratio")
    parser.add_argument("--min-frequency-frame-ratio", type=float, default=MIN_FREQUENCY_FRAME_RATIO, help="Minimum frame ratio for one frequency to be listed")
    parser.add_argument("--max-detected-freqs", type=int, default=MAX_DETECTED_FREQS, help="Maximum detected frequencies to write per IQ file")
    parser.add_argument("--ignore-freq-tolerance-hz", type=float, default=IGNORE_FREQ_TOLERANCE_HZ, help="Tolerance around ignored absolute frequencies")
    parser.add_argument("--freq-table", default="iq_detected_freqs.csv", help="CSV table for detected frequencies")
    parser.add_argument("--move-no-signal", default="", help="Move no-signal IQ files to this directory")
    parser.add_argument("--delete-no-signal", action="store_true", help="Permanently delete no-signal IQ files")
    parser.add_argument("--pattern", default="*.iq", help="File pattern when --input is a directory")
    parser.add_argument("--recursive", action="store_true", help="Recursively scan IQ files when --input is a directory")
    parser.add_argument("--clear-table", action="store_true", help="Clear the CSV table before this run")
    parser.add_argument("--watch", action="store_true", help="Keep watching the input directory for new IQ files")
    parser.add_argument("--watch-interval-sec", type=float, default=1.0, help="Directory polling interval in watch mode")
    parser.add_argument("--ready-checks", type=int, default=3, help="Stable size checks before processing a new IQ file")
    parser.add_argument("--ready-check-interval-sec", type=float, default=1.0, help="Delay between stable size checks")
    parser.add_argument("--ignore-existing", action="store_true", help="In watch mode, process only files created after startup")
    parser.add_argument("--parse-rf-from-filename", action="store_true", default=True, help="Parse fc..._fs... or cf..._sr... from IQ filename")
    return parser.parse_args()


def load_rtlsdr_u8_iq(path: Path, sample_rate: float, max_seconds: float) -> np.ndarray:
    count = -1
    if max_seconds and max_seconds > 0:
        count = int(round(sample_rate * max_seconds)) * 2

    raw = np.fromfile(str(path), dtype=np.uint8, count=count)
    if raw.size < 2:
        raise ValueError("IQ file is too small.")

    if raw.size % 2:
        raw = raw[:-1]

    raw = raw.astype(np.float32, copy=False)
    i = (raw[0::2] - 127.5) / 127.5
    q = (raw[1::2] - 127.5) / 127.5
    iq = i + 1j * q
    return (iq - np.mean(iq)).astype(np.complex64)


def looks_like_rf_params(center_freq: int, sample_rate: int, bandwidth: int | None = None) -> bool:
    if not (20_000_000 <= center_freq <= 2_000_000_000):
        return False
    if not (100_000 <= sample_rate <= 100_000_000):
        return False
    if bandwidth is not None and not (0 <= bandwidth <= 100_000_000):
        return False
    return True


def read_header_rf_params(path: Path) -> Tuple[float, float] | None:
    try:
        with path.open("rb") as file:
            head = file.read(HEADER_LEN)
    except OSError:
        return None

    if len(head) < HEADER_LEN:
        return None

    center_freq = struct.unpack_from("<I", head, HEADER_OFFSET_FC)[0]
    bandwidth = struct.unpack_from("<I", head, HEADER_OFFSET_BW)[0]
    sample_rate = struct.unpack_from("<I", head, HEADER_OFFSET_FS)[0]
    if looks_like_rf_params(center_freq, sample_rate, bandwidth):
        return float(center_freq), float(sample_rate)
    return None


def resolve_rf_params(path: Path, fallback_center_freq: float, fallback_sample_rate: float, parse_filename: bool) -> Tuple[float, float]:
    if parse_filename:
        for pattern in FILENAME_RF_PATTERNS:
            match = pattern.search(path.name)
            if match:
                center_freq = float(match.group("center"))
                sample_rate = float(match.group("sample"))
                return center_freq, sample_rate

        header_params = read_header_rf_params(path)
        if header_params is not None:
            return header_params

        match = FILENAME_MHZ_PREFIX_PATTERN.search(path.name)
        if match:
            center_freq = float(match.group("center")) * 1_000_000
            sample_rate = float(match.group("sample")) * 1_000_000
            return center_freq, sample_rate

    return fallback_center_freq, fallback_sample_rate


def wait_file_ready(path: Path, checks_required: int, interval_sec: float) -> bool:
    last_size = -1
    stable_checks = 0

    while True:
        if not path.exists():
            return False

        try:
            size = path.stat().st_size
        except OSError:
            stable_checks = 0
            last_size = -1
            time.sleep(interval_sec)
            continue

        if size > 0 and size == last_size:
            stable_checks += 1
            if stable_checks >= checks_required:
                return True
        else:
            stable_checks = 0
            last_size = size

        time.sleep(interval_sec)


def analyze_iq(
    iq: np.ndarray,
    sample_rate: float,
    center_freq: float,
    fft_size: int,
    hop_size: int,
    dc_guard_bins: int,
    edge_guard_bins: int,
    peak_threshold_db: float,
    strong_peak_threshold_db: float,
    min_signal_frame_ratio: float,
    min_occupied_bin_ratio: float,
    min_frequency_frame_ratio: float,
    max_detected_freqs: int,
    ignore_freq_tolerance_hz: float,
) -> SignalMetrics:
    if iq.size < fft_size:
        raise ValueError("IQ sample count is smaller than fft-size.")

    window = np.hanning(fft_size).astype(np.float32)
    freq_axis = np.fft.fftshift(np.fft.fftfreq(fft_size, d=1.0 / sample_rate))
    abs_freq_axis = center_freq + freq_axis
    center_bin = fft_size // 2
    dc_start = max(0, center_bin - dc_guard_bins)
    dc_end = min(fft_size, center_bin + dc_guard_bins + 1)
    ignore_mask = build_ignore_mask(abs_freq_axis, ignore_freq_tolerance_hz)

    frame_peak_margins = []
    frame_noises = []
    occupied_ratios = []
    signal_frames = 0
    best_peak_db = -np.inf
    best_freq_hz = center_freq
    bin_hit_counts = np.zeros(fft_size, dtype=np.int64)
    bin_peak_db = np.full(fft_size, -np.inf, dtype=np.float32)
    bin_margin_sum = np.zeros(fft_size, dtype=np.float64)

    for start in range(0, iq.size - fft_size + 1, hop_size):
        segment = iq[start:start + fft_size] * window
        spectrum = np.fft.fftshift(np.fft.fft(segment))
        power_db = 20.0 * np.log10(np.abs(spectrum) / fft_size + 1e-12)

        if dc_start < dc_end:
            power_db = power_db.copy()
            power_db[dc_start:dc_end] = np.nan
        elif edge_guard_bins > 0:
            power_db = power_db.copy()

        if edge_guard_bins > 0:
            power_db[:edge_guard_bins] = np.nan
            power_db[-edge_guard_bins:] = np.nan

        power_db[ignore_mask] = np.nan

        noise_floor = float(np.nanmedian(power_db))
        peak_bin = int(np.nanargmax(power_db))
        peak_db = float(power_db[peak_bin])
        peak_margin = peak_db - noise_floor
        occupied_ratio = float(np.nanmean(power_db > noise_floor + peak_threshold_db))
        signal_mask = np.nan_to_num(power_db > noise_floor + peak_threshold_db, nan=False)

        frame_noises.append(noise_floor)
        frame_peak_margins.append(peak_margin)
        occupied_ratios.append(occupied_ratio)
        bin_hit_counts += signal_mask.astype(np.int64)
        bin_peak_db = np.maximum(bin_peak_db, np.nan_to_num(power_db, nan=-np.inf))
        bin_margin_sum += np.nan_to_num(power_db - noise_floor, nan=0.0) * signal_mask

        if peak_margin >= peak_threshold_db:
            signal_frames += 1

        if peak_db > best_peak_db:
            best_peak_db = peak_db
            best_freq_hz = center_freq + float(freq_axis[peak_bin])

    frames = len(frame_peak_margins)
    signal_frame_ratio = signal_frames / frames if frames else 0.0
    occupied_bin_ratio = float(np.mean(occupied_ratios)) if occupied_ratios else 0.0
    max_peak_margin = float(np.max(frame_peak_margins))
    keep = signal_frame_ratio >= min_signal_frame_ratio and (
        occupied_bin_ratio >= min_occupied_bin_ratio
        or max_peak_margin >= strong_peak_threshold_db
    )
    detected_freqs = detect_frequency_candidates(
        freq_axis=freq_axis,
        center_freq=center_freq,
        bin_hit_counts=bin_hit_counts,
        bin_peak_db=bin_peak_db,
        bin_margin_sum=bin_margin_sum,
        frames=frames,
        min_frequency_frame_ratio=min_frequency_frame_ratio,
        max_detected_freqs=max_detected_freqs,
        fallback_freq_hz=best_freq_hz,
        fallback_peak_db=best_peak_db,
        keep=keep,
    )

    return SignalMetrics(
        frames=frames,
        duration_sec=iq.size / sample_rate,
        median_noise_db=float(np.median(frame_noises)),
        median_peak_margin_db=float(np.median(frame_peak_margins)),
        max_peak_margin_db=max_peak_margin,
        signal_frame_ratio=signal_frame_ratio,
        occupied_bin_ratio=occupied_bin_ratio,
        strongest_freq_hz=best_freq_hz,
        strongest_freq_mhz=best_freq_hz / 1e6,
        keep=keep,
        detected_freqs=detected_freqs,
    )


def detect_frequency_candidates(
    freq_axis: np.ndarray,
    center_freq: float,
    bin_hit_counts: np.ndarray,
    bin_peak_db: np.ndarray,
    bin_margin_sum: np.ndarray,
    frames: int,
    min_frequency_frame_ratio: float,
    max_detected_freqs: int,
    fallback_freq_hz: float,
    fallback_peak_db: float,
    keep: bool,
) -> List[DetectedFrequency]:
    if frames <= 0:
        return []

    hit_ratios = bin_hit_counts / float(frames)
    candidate_bins = np.flatnonzero(hit_ratios >= min_frequency_frame_ratio)
    groups = group_adjacent_bins(candidate_bins)

    detected = []
    for group in groups:
        best_local = int(group[np.argmax(bin_peak_db[group])])
        hits = int(bin_hit_counts[best_local])
        mean_margin = float(bin_margin_sum[best_local] / max(hits, 1))
        freq_hz = center_freq + float(freq_axis[best_local])
        detected.append(
            DetectedFrequency(
                freq_hz=freq_hz,
                freq_mhz=freq_hz / 1e6,
                offset_hz=freq_hz - center_freq,
                bin_index=best_local,
                frame_ratio=float(hit_ratios[best_local]),
                peak_db=float(bin_peak_db[best_local]),
                mean_margin_db=mean_margin,
            )
        )

    detected.sort(key=lambda item: (item.frame_ratio, item.peak_db), reverse=True)
    detected = detected[:max_detected_freqs]

    if keep and not detected:
        detected.append(
            DetectedFrequency(
                freq_hz=fallback_freq_hz,
                freq_mhz=fallback_freq_hz / 1e6,
                offset_hz=fallback_freq_hz - center_freq,
                bin_index=int(np.argmin(np.abs(center_freq + freq_axis - fallback_freq_hz))),
                frame_ratio=0.0,
                peak_db=float(fallback_peak_db),
                mean_margin_db=0.0,
            )
        )

    return detected


def build_ignore_mask(abs_freq_axis: np.ndarray, tolerance_hz: float) -> np.ndarray:
    mask = np.zeros(abs_freq_axis.shape, dtype=bool)
    if tolerance_hz <= 0:
        return mask

    for ignore_freq in IGNORE_FREQS_HZ:
        mask |= np.abs(abs_freq_axis - ignore_freq) <= tolerance_hz
    return mask


def group_adjacent_bins(bins: np.ndarray) -> List[np.ndarray]:
    if bins.size == 0:
        return []

    groups = []
    start = 0
    for idx in range(1, bins.size):
        if bins[idx] != bins[idx - 1] + 1:
            groups.append(bins[start:idx])
            start = idx
    groups.append(bins[start:])
    return groups


def iter_iq_files(input_path: Path, pattern: str, recursive: bool):
    if input_path.is_dir():
        if recursive:
            yield from sorted(input_path.rglob(pattern))
        else:
            yield from sorted(input_path.glob(pattern))
    else:
        yield input_path


def clear_frequency_table(table_path: str) -> None:
    if not table_path:
        return

    output_path = Path(table_path)
    if output_path.exists():
        output_path.unlink()
        print(f"Cleared frequency table: {output_path}")


def sidecar_metadata_paths(path: Path) -> List[Path]:
    return [path.with_suffix(".json")]


def unique_target_path(target: Path) -> Path:
    if not target.exists():
        return target

    stem = target.stem
    suffix = target.suffix
    index = 1
    while target.exists():
        target = target.with_name(f"{stem}_{index}{suffix}")
        index += 1
    return target


def maybe_move_no_signal(path: Path, move_dir: str, keep: bool) -> None:
    if keep or not move_dir:
        return

    if not path.exists():
        print(f"No-signal file already removed: {path}")
        return

    target_dir = Path(move_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = unique_target_path(target_dir / path.name)
    sidecar_targets = [
        (sidecar, unique_target_path(target.with_suffix(sidecar.suffix)))
        for sidecar in sidecar_metadata_paths(path)
        if sidecar.exists()
    ]

    try:
        shutil.move(str(path), str(target))
        print(f"Moved no-signal file to: {target}")
        for sidecar, sidecar_target in sidecar_targets:
            try:
                shutil.move(str(sidecar), str(sidecar_target))
                print(f"Moved no-signal metadata to: {sidecar_target}")
            except FileNotFoundError:
                print(f"No-signal metadata already removed: {sidecar}")
    except FileNotFoundError:
        print(f"No-signal file already removed: {path}")


def maybe_delete_no_signal(path: Path, delete_no_signal: bool, keep: bool) -> None:
    if keep or not delete_no_signal:
        return

    delete_targets = [path, *sidecar_metadata_paths(path)]
    for target in delete_targets:
        try:
            target.unlink()
            if target == path:
                print(f"Deleted no-signal IQ: {target}")
            else:
                print(f"Deleted no-signal metadata JSON: {target}")
        except FileNotFoundError:
            if target == path:
                print(f"No-signal IQ already removed: {target}")
            else:
                print(f"No-signal metadata JSON already removed: {target}")


def append_frequency_table(path: Path, metrics: SignalMetrics, table_path: str, center_freq: float) -> None:
    if not table_path:
        return

    output_path = Path(table_path)
    output_path.parent.mkdir(parents=True, exist_ok=True) if output_path.parent != Path("") else None
    write_header = not output_path.exists() or output_path.stat().st_size == 0

    fieldnames = [
        "iq_file",
        "decision",
        "center_freq_hz",
        "detected_freq_hz",
        "detected_freq_mhz",
        "offset_hz",
        "bin_index",
        "freq_frame_ratio",
        "peak_db",
        "mean_margin_db",
        "file_signal_frame_ratio",
        "file_occupied_bin_ratio",
        "file_duration_sec",
    ]

    with output_path.open("a", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        if write_header:
            writer.writeheader()

        decision = "KEEP" if metrics.keep else "NO_SIGNAL"
        if not metrics.detected_freqs:
            writer.writerow(
                {
                    "iq_file": str(path),
                    "decision": decision,
                    "center_freq_hz": f"{center_freq:.0f}",
                    "detected_freq_hz": "",
                    "detected_freq_mhz": "",
                    "offset_hz": "",
                    "bin_index": "",
                    "freq_frame_ratio": "",
                    "peak_db": "",
                    "mean_margin_db": "",
                    "file_signal_frame_ratio": f"{metrics.signal_frame_ratio:.6f}",
                    "file_occupied_bin_ratio": f"{metrics.occupied_bin_ratio:.8f}",
                    "file_duration_sec": f"{metrics.duration_sec:.3f}",
                }
            )
            return

        for freq in metrics.detected_freqs:
            writer.writerow(
                {
                    "iq_file": str(path),
                    "decision": decision,
                    "center_freq_hz": f"{center_freq:.0f}",
                    "detected_freq_hz": f"{freq.freq_hz:.0f}",
                    "detected_freq_mhz": f"{freq.freq_mhz:.6f}",
                    "offset_hz": f"{freq.offset_hz:.0f}",
                    "bin_index": freq.bin_index,
                    "freq_frame_ratio": f"{freq.frame_ratio:.6f}",
                    "peak_db": f"{freq.peak_db:.2f}",
                    "mean_margin_db": f"{freq.mean_margin_db:.2f}",
                    "file_signal_frame_ratio": f"{metrics.signal_frame_ratio:.6f}",
                    "file_occupied_bin_ratio": f"{metrics.occupied_bin_ratio:.8f}",
                    "file_duration_sec": f"{metrics.duration_sec:.3f}",
                }
            )

    print(f"Frequency table updated: {output_path}")


def print_metrics(path: Path, metrics: SignalMetrics) -> None:
    decision = "KEEP" if metrics.keep else "NO SIGNAL"
    print("=" * 80)
    print(f"File: {path}")
    print(f"Decision: {decision}")
    print(f"Duration analyzed: {metrics.duration_sec:.3f} s")
    print(f"Frames: {metrics.frames}")
    print(f"Median noise floor: {metrics.median_noise_db:.2f} dB")
    print(f"Median peak margin: {metrics.median_peak_margin_db:.2f} dB")
    print(f"Max peak margin: {metrics.max_peak_margin_db:.2f} dB")
    print(f"Signal frame ratio: {metrics.signal_frame_ratio:.3f}")
    print(f"Occupied bin ratio: {metrics.occupied_bin_ratio:.5f}")
    print(f"Strongest frequency: {metrics.strongest_freq_mhz:.6f} MHz")
    if metrics.detected_freqs:
        print("Detected frequencies:")
        for freq in metrics.detected_freqs:
            print(
                f"  {freq.freq_mhz:.6f} MHz | "
                f"offset={freq.offset_hz:.0f} Hz | "
                f"frame_ratio={freq.frame_ratio:.3f} | "
                f"peak={freq.peak_db:.2f} dB"
            )
    else:
        print("Detected frequencies: none")


def process_iq_file(path: Path, args) -> None:
    center_freq, sample_rate = resolve_rf_params(
        path=path,
        fallback_center_freq=args.center_freq,
        fallback_sample_rate=args.sample_rate,
        parse_filename=args.parse_rf_from_filename,
    )

    print(f"RF params: center_freq={center_freq:.0f} Hz, sample_rate={sample_rate:.0f} Hz")
    iq = load_rtlsdr_u8_iq(path, sample_rate, args.max_seconds)
    metrics = analyze_iq(
        iq=iq,
        sample_rate=sample_rate,
        center_freq=center_freq,
        fft_size=args.fft_size,
        hop_size=args.hop_size,
        dc_guard_bins=args.dc_guard_bins,
        edge_guard_bins=args.edge_guard_bins,
        peak_threshold_db=args.peak_threshold_db,
        strong_peak_threshold_db=args.strong_peak_threshold_db,
        min_signal_frame_ratio=args.min_signal_frame_ratio,
        min_occupied_bin_ratio=args.min_occupied_bin_ratio,
        min_frequency_frame_ratio=args.min_frequency_frame_ratio,
        max_detected_freqs=args.max_detected_freqs,
        ignore_freq_tolerance_hz=args.ignore_freq_tolerance_hz,
    )
    print_metrics(path, metrics)
    append_frequency_table(path, metrics, args.freq_table, center_freq)
    if args.delete_no_signal:
        maybe_delete_no_signal(path, args.delete_no_signal, metrics.keep)
    else:
        maybe_move_no_signal(path, args.move_no_signal, metrics.keep)


def watch_iq_folder(input_path: Path, args) -> None:
    if not input_path.is_dir():
        raise ValueError("--watch requires --input to be a directory.")

    seen = set()
    if args.ignore_existing:
        seen.update(path.resolve() for path in iter_iq_files(input_path, args.pattern, args.recursive))
        print(f"Ignoring {len(seen)} existing IQ file(s).")

    print(f"Watching folder: {input_path}")
    print(f"Pattern: {args.pattern}")
    print("Press Ctrl+C to stop.")

    while True:
        try:
            files = list(iter_iq_files(input_path, args.pattern, args.recursive))
            for path in files:
                key = path.resolve()
                if key in seen:
                    continue

                print("=" * 80)
                print(f"New IQ file detected: {path}")
                if not wait_file_ready(path, args.ready_checks, args.ready_check_interval_sec):
                    print(f"File disappeared before it became ready: {path}")
                    seen.add(key)
                    continue

                try:
                    process_iq_file(path, args)
                except Exception as exc:
                    print("=" * 80)
                    print(f"File: {path}")
                    print("Decision: ERROR")
                    print(f"Reason: {exc}")
                seen.add(key)

            time.sleep(args.watch_interval_sec)
        except KeyboardInterrupt:
            print("Watch stopped by user.")
            return


def main():
    args = parse_args()
    if args.move_no_signal and args.delete_no_signal:
        raise ValueError("Use either --move-no-signal or --delete-no-signal, not both.")

    input_path = Path(args.input)
    clear_frequency_table(args.freq_table) if args.clear_table else None

    if args.watch:
        watch_iq_folder(input_path, args)
        return

    files = list(iter_iq_files(input_path, args.pattern, args.recursive))

    if not files:
        raise FileNotFoundError(f"No IQ files matched: {input_path}")

    print(f"Found {len(files)} IQ file(s).")

    for path in files:
        try:
            process_iq_file(path, args)
        except Exception as exc:
            print("=" * 80)
            print(f"File: {path}")
            print(f"Decision: ERROR")
            print(f"Reason: {exc}")


if __name__ == "__main__":
    main()

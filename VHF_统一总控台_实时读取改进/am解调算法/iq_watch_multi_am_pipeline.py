# -*- coding: utf-8 -*-
"""
Watch IQ files, judge whether they contain signal, demodulate detected AM
channels, classify the audio locally, and optionally upload alarm events.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Sequence
from urllib import request
from urllib.error import URLError

import numpy as np


THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parent

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from iq_signal_judge import (  # noqa: E402
    append_frequency_table,
    analyze_iq,
    iter_iq_files,
    maybe_delete_no_signal,
    maybe_move_no_signal,
    print_metrics,
    resolve_rf_params,
    wait_file_ready,
)
from multi_channel_am_demod import (  # noqa: E402
    demodulate_multi,
    read_iq,
    safe_freq_label,
    validate_channels,
    write_wav,
)
from alarm_iq_artifacts import create_iq_artifact  # noqa: E402
from yamnet_alarm_local import (  # noqa: E402
    AlarmConfig,
    AudioAlarmResult,
    WindowPrediction,
    YAMNetAlarmDetector,
    format_alarm_summary,
    show_local_popup,
)


DEFAULT_INPUT = r"\\192.168.88.100\airband"
DEFAULT_FREQ_TABLE = str(ROOT_DIR / "iq_detected_freqs.csv")
DEFAULT_RESULT_TABLE = str(THIS_DIR / "multi_am_pipeline_results.csv")
DEFAULT_OUTPUT_DIR = str(THIS_DIR / "auto_multi_am_output")
DEFAULT_ALARM_TABLE = str(THIS_DIR / "yamnet_alarm_results.csv")
DEFAULT_ALARM_WINDOW_TABLE = str(THIS_DIR / "yamnet_window_results.csv")
DEFAULT_UNKNOWN_FREQ_TABLE = str(THIS_DIR / "unknown_detected_freqs.csv")
DEFAULT_CROSS_IQ_ALARM_TABLE = str(THIS_DIR / "cross_iq_alarm_results.csv")
CROSS_IQ_ALARM_STATE: dict[str, dict[str, object]] = {}
FIXED_CHANNEL_CONFIG_CACHE: dict[str, object] = {
    "path": "",
    "mtime_ns": -1,
    "size": -1,
    "text": "",
}


@dataclass(frozen=True)
class ProcessOutcome:
    center_freq: float
    sample_rate: float
    detected_freqs: List[float]
    output_files: List[Path]
    alarm_results: List[AudioAlarmResult]


@dataclass
class PipelineMetricStats:
    count: int = 0
    total_queue_wait_ms: int = 0
    max_queue_wait_ms: int = 0
    total_process_ms: int = 0
    max_process_ms: int = 0

    def add(self, queue_wait_ms: int, process_ms: int) -> None:
        self.count += 1
        self.total_queue_wait_ms += queue_wait_ms
        self.max_queue_wait_ms = max(self.max_queue_wait_ms, queue_wait_ms)
        self.total_process_ms += process_ms
        self.max_process_ms = max(self.max_process_ms, process_ms)

    @property
    def avg_queue_wait_ms(self) -> int:
        return int(round(self.total_queue_wait_ms / self.count)) if self.count else 0

    @property
    def avg_process_ms(self) -> int:
        return int(round(self.total_process_ms / self.count)) if self.count else 0


PIPELINE_METRIC_STATS = PipelineMetricStats()


def parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Watch IQ files, judge signal, demodulate detected AM channels, "
            "run local YAMNet alarm classification, and optionally upload alarms."
        )
    )
    parser.add_argument("--input", default=DEFAULT_INPUT, help="IQ file or directory to watch")
    parser.add_argument("--pattern", default="*.iq", help="File pattern when --input is a directory")
    parser.add_argument("--recursive", action="store_true", help="Recursively scan IQ files")
    parser.add_argument("--watch", action="store_true", help="Keep watching the input directory for new IQ files")
    parser.add_argument("--watch-interval-sec", type=float, default=1.0, help="Directory polling interval in watch mode")
    parser.add_argument("--ready-checks", type=int, default=3, help="Stable size checks before processing a new IQ file")
    parser.add_argument("--ready-check-interval-sec", type=float, default=1.0, help="Delay between stable size checks")
    parser.add_argument("--ignore-existing", action="store_true", help="In watch mode, process only files created after startup")

    parser.add_argument("--sample-rate", type=float, default=2_048_000, help="Fallback IQ sample rate in Hz")
    parser.add_argument("--center-freq", type=float, default=120_400_000, help="Fallback center frequency in Hz")
    parser.add_argument("--parse-rf-from-filename", action="store_true", default=True, help="Parse fc..._fs... or cf..._sr... from IQ filename")
    parser.add_argument("--max-seconds", type=float, default=10.0, help="Analyze/demodulate only this many seconds; 0 means full file")

    parser.add_argument("--judge-fft-size", type=int, default=4096, help="FFT size for signal judgment")
    parser.add_argument("--judge-hop-size", type=int, default=2048, help="FFT hop size for signal judgment")
    parser.add_argument("--dc-guard-bins", type=int, default=5, help="Ignore this many bins around DC")
    parser.add_argument("--edge-guard-bins", type=int, default=8, help="Ignore this many bins at both FFT edges")
    parser.add_argument("--peak-threshold-db", type=float, default=12.0, help="Frame peak must exceed noise floor by this dB")
    parser.add_argument("--strong-peak-threshold-db", type=float, default=20.0, help="Keep if any peak exceeds noise floor by this dB")
    parser.add_argument("--min-signal-frame-ratio", type=float, default=0.05, help="Minimum ratio of frames with signal")
    parser.add_argument("--min-occupied-bin-ratio", type=float, default=0.0008, help="Minimum average occupied-bin ratio")
    parser.add_argument("--min-frequency-frame-ratio", type=float, default=0.02, help="Minimum frame ratio for one frequency to be listed")
    parser.add_argument("--max-detected-freqs", type=int, default=8, help="Maximum detected frequencies used for AM demod")
    parser.add_argument("--ignore-freq-tolerance-hz", type=float, default=50_000, help="Tolerance around ignored absolute frequencies")
    parser.add_argument("--freq-table", default=DEFAULT_FREQ_TABLE, help="CSV table for detected frequencies")
    parser.add_argument(
        "--fixed-channels",
        default="",
        help="Comma-separated fixed channel frequencies, e.g. 119.6M,120.196M. When set, skip full-spectrum auto frequency search.",
    )
    parser.add_argument("--fixed-channels-config", default="", help="Reload fixed channel frequencies from this target config JSON before each IQ file")
    parser.add_argument("--fixed-energy-check", action="store_true", help="Only check energy near fixed channels before demodulating")
    parser.add_argument("--fixed-energy-fft-size", type=int, default=4096, help="FFT size for fixed-channel energy check")
    parser.add_argument("--fixed-energy-hop-size", type=int, default=8192, help="Hop size for fixed-channel energy check")
    parser.add_argument("--fixed-energy-threshold-db", type=float, default=12.0, help="Target bin must exceed nearby noise by this dB")
    parser.add_argument("--fixed-energy-min-signal-ratio", type=float, default=0.05, help="Minimum hit ratio for fixed-channel KEEP decision")
    parser.add_argument("--enable-unknown-scan", action="store_true", help="Scan each IQ window for strong frequencies away from configured fixed channels")
    parser.add_argument("--unknown-scan-every-n-files", type=int, default=1, help="Run unknown scan once every N processed IQ files")
    parser.add_argument("--unknown-freq-table", default=DEFAULT_UNKNOWN_FREQ_TABLE, help="CSV table for unknown/interference frequency candidates")
    parser.add_argument("--unknown-ignore-known-hz", type=float, default=50_000.0, help="Candidate is unknown only if farther than this from known fixed channels")
    parser.add_argument("--unknown-min-margin-db", type=float, default=12.0, help="Minimum candidate mean margin for unknown frequency output")
    parser.add_argument("--unknown-max-freqs", type=int, default=3, help="Maximum unknown candidates written per IQ file")
    parser.add_argument("--unknown-fft-size", type=int, default=4096, help="FFT size for unknown frequency scan")
    parser.add_argument("--unknown-hop-size", type=int, default=8192, help="Hop size for unknown frequency scan")
    parser.add_argument("--unknown-min-frequency-frame-ratio", type=float, default=0.05, help="Minimum frame ratio for unknown candidate output")

    parser.add_argument("--input-format", default="cu8", choices=["cu8", "cs8", "cs16", "cf32"], help="IQ format for AM demodulator")
    parser.add_argument("--skip-bytes", type=int, default=0, help="Bytes to skip before IQ samples in demodulator")
    parser.add_argument("--audio-rate", type=float, default=16_000.0, help="Target audio rate in Hz")
    parser.add_argument(
        "--demod-method",
        default="sdr-narrowband",
        choices=["sdr-narrowband", "fft-bin"],
        help="AM demod method. sdr-narrowband uses mix/downsample/envelope; fft-bin is the original method.",
    )
    parser.add_argument("--demod-fft-size", type=int, default=1024, help="FFT size used for AM demodulation")
    parser.add_argument("--demod-bandwidth", type=float, default=10_000.0, help="Bandwidth in Hz for sdr-narrowband demodulation")
    parser.add_argument("--demod-decim", type=int, default=32, help="Early decimation factor for sdr-narrowband demodulation")
    parser.add_argument(
        "--demod-decim-method",
        default="moving-average",
        choices=["moving-average", "block"],
        help="Early decimation method for sdr-narrowband demodulation",
    )
    parser.add_argument(
        "--demod-workers",
        type=int,
        default=1,
        help="Parallel workers for sdr-narrowband demodulation across channels; 1 keeps serial",
    )
    parser.add_argument("--ampfactor", type=float, default=1.0, help="Extra output gain for demodulated audio")
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR, help="Directory for output WAV files")
    parser.add_argument("--result-table", default=DEFAULT_RESULT_TABLE, help="CSV table describing demodulation outputs")
    parser.add_argument("--prefix", default="am", help="Output WAV filename prefix")

    parser.add_argument("--alarm-table", default=DEFAULT_ALARM_TABLE, help="CSV table for local YAMNet alarm results")
    parser.add_argument("--alarm-window-table", default=DEFAULT_ALARM_WINDOW_TABLE, help="CSV table for per-window YAMNet results")
    parser.add_argument("--alarm-artifact-dir", default=str(THIS_DIR / "alarm_archive"), help="Directory for IQ files captured at final alarm transitions")
    parser.add_argument("--enable-yamnet-alert", action="store_true", help="Run local YAMNet classifier on demodulated WAV files")
    parser.add_argument("--popup-result", action="store_true", help="Show a local popup for alarm or non-alarm")
    parser.add_argument("--popup-timeout-sec", type=float, default=8.0, help="Auto-close timeout for local popup; 0 means no auto-close")
    parser.add_argument("--yamnet-path", default=str(ROOT_DIR / "yamnet_1"), help="Local YAMNet saved_model directory")
    parser.add_argument("--alarm-model-path", default=str(ROOT_DIR / "my_yamnet_jam_model_v6"), help="Local alarm classifier saved_model directory")
    parser.add_argument("--warmup-yamnet-on-start", action="store_true", help="Load and warm up YAMNet/alarm models before watching or processing IQ files")
    parser.add_argument("--warmup-pipeline-on-start", action="store_true", help="Warm up demodulation and alarm analysis before watching IQ files")
    parser.add_argument("--warmup-alarm-analysis-on-start", action="store_true", help="Run one full audio alarm analysis during startup warmup")
    parser.add_argument("--warmup-seconds", type=float, default=0.25, help="Synthetic IQ seconds used for startup pipeline warmup")
    parser.add_argument("--alarm-sample-rate", type=int, default=16000, help="Sample rate used by the alarm classifier")
    parser.add_argument("--alarm-window-seconds", type=float, default=2.0, help="Sliding window size for alarm classifier")
    parser.add_argument("--alarm-step-seconds", type=float, default=1.0, help="Sliding step size for alarm classifier")
    parser.add_argument("--alarm-frame-thresh", type=float, default=0.60, help="Per-window alarm probability threshold")
    parser.add_argument("--alarm-min-bad-windows", type=int, default=4, help="Minimum number of bad windows to mark audio as alarm")
    parser.add_argument("--alarm-min-consecutive-bad-windows", type=int, default=3, help="Minimum consecutive bad windows to mark audio as alarm")
    parser.add_argument("--enable-cross-iq-alarm", action="store_true", help="Accumulate bad audio decisions across consecutive IQ files per frequency")
    parser.add_argument("--cross-iq-window-files", type=int, default=5, help="Number of consecutive IQ/audio files considered one cross-IQ decision window")
    parser.add_argument("--cross-iq-bad-ratio", type=float, default=0.60, help="Required consecutive bad ratio across cross-IQ window files")
    parser.add_argument("--cross-iq-table", default=DEFAULT_CROSS_IQ_ALARM_TABLE, help="CSV table for cross-IQ alarm state")
    parser.add_argument(
        "--test-force-bad-iq-files",
        type=int,
        default=0,
        help="TEST ONLY: override YAMNet results as Bad for the first N processed IQ files",
    )
    parser.add_argument(
        "--test-force-window-pattern",
        default="",
        help="TEST ONLY: repeat a per-band window pattern such as BAD,NORMAL,BAD,NORMAL,BAD",
    )

    parser.add_argument("--alarm-upload-url", default="", help="HTTP endpoint for ALARM event JSON upload")
    parser.add_argument("--alarm-upload-token", default="", help="Optional Bearer token for alarm upload")
    parser.add_argument("--alarm-upload-timeout-sec", type=float, default=5.0, help="HTTP upload timeout in seconds")
    parser.add_argument("--alarm-site-id", default="", help="Optional site/station id included in upload payload")
    parser.add_argument("--alarm-device-id", default="", help="Optional local device id included in upload payload")
    parser.add_argument("--alarm-location-label", default="", help="Optional human-readable location label")
    parser.add_argument("--alarm-latitude", default="", help="Optional manual latitude included in upload payload")
    parser.add_argument("--alarm-longitude", default="", help="Optional manual longitude included in upload payload")
    parser.add_argument("--alarm-use-ip-location", action="store_true", help="Use public IP geolocation when manual latitude/longitude are empty")

    parser.add_argument("--move-no-signal", default="", help="Move no-signal IQ files to this directory")
    parser.add_argument("--delete-no-signal", action="store_true", help="Permanently delete no-signal IQ files")
    parser.add_argument("--clear-result-table", action="store_true", help="Clear the pipeline result CSV before this run")
    parser.add_argument("--clear-freq-table", action="store_true", help="Clear the frequency CSV before this run")
    parser.add_argument("--clear-unknown-freq-table", action="store_true", help="Clear the unknown frequency CSV before this run")
    parser.add_argument("--clear-cross-iq-table", action="store_true", help="Clear the cross-IQ alarm CSV before this run")
    parser.add_argument("--clear-alarm-table", action="store_true", help="Clear the alarm CSV before this run")
    parser.add_argument("--clear-alarm-window-table", action="store_true", help="Clear the per-window alarm CSV before this run")
    return parser.parse_args()


def parse_frequency_text(text: str) -> float:
    value = text.strip().lower().replace("_", "").replace(",", "")
    multipliers = {
        "ghz": 1_000_000_000.0,
        "g": 1_000_000_000.0,
        "mhz": 1_000_000.0,
        "m": 1_000_000.0,
        "khz": 1_000.0,
        "k": 1_000.0,
        "hz": 1.0,
    }
    for suffix, multiplier in sorted(multipliers.items(), key=lambda item: -len(item[0])):
        if value.endswith(suffix):
            return float(value[: -len(suffix)]) * multiplier
    return float(value)


def parse_fixed_channels(text: str) -> List[float]:
    cleaned = str(text).strip().lower()
    if cleaned in {"", "auto", "none", "null"}:
        return []
    freqs = [parse_frequency_text(part) for part in str(text).split(",") if part.strip()]
    return dedupe_preserve_order(freqs)


def load_fixed_channels_text(args) -> str:
    config_path_text = getattr(args, "fixed_channels_config", "")
    if not config_path_text:
        return args.fixed_channels
    path = Path(config_path_text)
    try:
        stat = path.stat()
    except (OSError, json.JSONDecodeError) as exc:
        print(f"WARNING: fixed channel config read failed: {path}: {exc}; using startup fixed channels")
        return args.fixed_channels

    cache_path = str(path)
    if (
        FIXED_CHANNEL_CONFIG_CACHE.get("path") == cache_path
        and FIXED_CHANNEL_CONFIG_CACHE.get("mtime_ns") == stat.st_mtime_ns
        and FIXED_CHANNEL_CONFIG_CACHE.get("size") == stat.st_size
    ):
        cached_text = str(FIXED_CHANNEL_CONFIG_CACHE.get("text", ""))
        return cached_text or args.fixed_channels

    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"WARNING: fixed channel config read failed: {path}: {exc}; using startup fixed channels")
        return args.fixed_channels
    targets = payload.get("target_freqs", []) if isinstance(payload, dict) else payload
    if isinstance(targets, str):
        text = targets
    elif isinstance(targets, list):
        text = ",".join(str(item).strip() for item in targets if str(item).strip())
    else:
        text = args.fixed_channels
    FIXED_CHANNEL_CONFIG_CACHE.update({
        "path": cache_path,
        "mtime_ns": stat.st_mtime_ns,
        "size": stat.st_size,
        "text": text,
    })
    return text


def load_band_mode(path: Path) -> str:
    payload = load_iq_metadata(path)
    if not payload:
        return ""
    return str(payload.get("band_mode", "")).strip().lower()


def load_iq_metadata(path: Path) -> dict[str, object]:
    metadata_path = path.with_suffix(".json")
    try:
        payload = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return payload


def _band_identity_from_metadata(path: Path) -> tuple[str, int, int, str]:
    metadata = load_iq_metadata(path)
    profile_name = str(metadata.get("profile_name", "") or "").strip()
    band_name = str(metadata.get("band_name", "") or "").strip()
    band_label = str(metadata.get("band_label", "") or "").strip()
    if not band_name and profile_name:
        band_name = re.sub(r"_w\d+$", "", profile_name).strip()
    if not band_name and band_label:
        band_name = band_label
    if not band_name:
        band_name = re.sub(r"_fc\d+.*$", "", path.stem).strip()
    window_index = 0
    window_count = 0
    try:
        window_index = int(metadata.get("band_window_index") or 0)
    except (TypeError, ValueError):
        window_index = 0
    try:
        window_count = int(metadata.get("band_window_count") or 0)
    except (TypeError, ValueError):
        window_count = 0
    return band_name, window_index, window_count, band_label


def filter_channels_in_band(
    channel_freqs: Sequence[float],
    center_freq: float,
    sample_rate: float,
    guard_hz: float = 0.0,
) -> List[float]:
    half_bw = max(0.0, sample_rate / 2.0 - guard_hz)
    return [freq for freq in channel_freqs if abs(freq - center_freq) <= half_bw]


def fixed_channel_energy_keep(
    iq: np.ndarray,
    center_freq: float,
    sample_rate: float,
    channel_freqs: Sequence[float],
    fft_size: int,
    hop_size: int,
    threshold_db: float,
    min_signal_ratio: float,
) -> tuple[bool, float]:
    if iq.size < fft_size:
        return False, 0.0

    frames = 1 + (iq.size - fft_size) // hop_size
    view = np.lib.stride_tricks.as_strided(
        iq,
        shape=(frames, fft_size),
        strides=(iq.strides[0] * hop_size, iq.strides[0]),
        writeable=False,
    )
    window = np.hamming(fft_size).astype(np.complex64)
    n = np.arange(fft_size, dtype=np.float32)
    any_hits = None

    for freq in channel_freqs:
        target_bin = int(round((freq - center_freq) / sample_rate * fft_size)) % fft_size
        target_offsets = [-1, 0, 1]
        noise_offsets = [-80, -64, -48, -32, -16, 16, 32, 48, 64, 80]
        bins = [(target_bin + offset) % fft_size for offset in (target_offsets + noise_offsets)]
        mat = np.stack(
            [
                window * np.exp((-2j * np.pi * bin_idx * n / fft_size)).astype(np.complex64)
                for bin_idx in bins
            ],
            axis=1,
        )
        hits = []
        for start in range(0, frames, 256):
            vals = view[start:start + 256] @ mat
            mags_db = 20.0 * np.log10(np.abs(vals) + 1e-12)
            target_peak = np.max(mags_db[:, :len(target_offsets)], axis=1)
            noise_floor = np.median(mags_db[:, len(target_offsets):], axis=1)
            hits.append(target_peak - noise_floor >= threshold_db)
        channel_hits = np.concatenate(hits)
        any_hits = channel_hits if any_hits is None else np.logical_or(any_hits, channel_hits)

    signal_ratio = float(np.mean(any_hits)) if any_hits is not None and any_hits.size else 0.0
    return signal_ratio >= min_signal_ratio, signal_ratio


def clear_csv_if_needed(path_text: str, enabled: bool) -> None:
    if not enabled or not path_text:
        return

    path = Path(path_text)
    if path.exists():
        path.unlink()
        print(f"Cleared CSV: {path}")


def dedupe_preserve_order(freqs: Sequence[float]) -> List[float]:
    seen = set()
    result = []
    for freq in freqs:
        key = int(round(freq))
        if key in seen:
            continue
        seen.add(key)
        result.append(float(key))
    return result


def make_output_subdir(base_output_dir: str, iq_path: Path) -> Path:
    output_dir = Path(base_output_dir)
    return output_dir / iq_path.stem


def append_pipeline_result(
    table_path_text: str,
    iq_path: Path,
    decision: str,
    center_freq: float,
    sample_rate: float,
    detected_freqs: Sequence[float],
    output_files: Sequence[Path],
    note: str,
) -> None:
    if not table_path_text:
        return

    table_path = Path(table_path_text)
    if table_path.parent != Path(""):
        table_path.parent.mkdir(parents=True, exist_ok=True)

    write_header = not table_path.exists() or table_path.stat().st_size == 0
    fieldnames = [
        "iq_file",
        "decision",
        "center_freq_hz",
        "sample_rate_hz",
        "detected_freqs_hz",
        "output_files",
        "note",
    ]

    with table_path.open("a", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        if write_header:
            writer.writeheader()

        writer.writerow(
            {
                "iq_file": str(iq_path),
                "decision": decision,
                "center_freq_hz": f"{center_freq:.0f}",
                "sample_rate_hz": f"{sample_rate:.0f}",
                "detected_freqs_hz": ",".join(f"{int(round(freq))}" for freq in detected_freqs),
                "output_files": ",".join(str(path) for path in output_files),
                "note": note,
            }
        )


def append_unknown_frequency_rows(
    table_path_text: str,
    iq_path: Path,
    center_freq: float,
    sample_rate: float,
    metrics,
    known_freqs: Sequence[float],
    ignore_known_hz: float,
    min_margin_db: float,
    max_freqs: int,
) -> int:
    if not table_path_text or max_freqs <= 0:
        return 0

    rows = []
    for freq in metrics.detected_freqs:
        nearest_known = min(known_freqs, key=lambda item: abs(item - freq.freq_hz)) if known_freqs else None
        nearest_delta = abs(nearest_known - freq.freq_hz) if nearest_known is not None else float("inf")
        if nearest_delta <= ignore_known_hz:
            continue
        if freq.mean_margin_db < min_margin_db:
            continue
        rows.append((freq, nearest_known, nearest_delta))

    rows.sort(key=lambda item: (item[0].mean_margin_db, item[0].frame_ratio), reverse=True)
    rows = rows[:max_freqs]
    if not rows:
        return 0

    table_path = Path(table_path_text)
    if table_path.parent != Path(""):
        table_path.parent.mkdir(parents=True, exist_ok=True)

    write_header = not table_path.exists() or table_path.stat().st_size == 0
    fieldnames = [
        "event_time_local",
        "iq_file",
        "center_freq_hz",
        "sample_rate_hz",
        "detected_freq_hz",
        "detected_freq_mhz",
        "offset_hz",
        "nearest_known_freq_hz",
        "nearest_known_delta_hz",
        "frame_ratio",
        "peak_db",
        "mean_margin_db",
        "file_signal_frame_ratio",
        "file_occupied_bin_ratio",
        "decision",
    ]

    now = datetime.now().astimezone().isoformat(timespec="seconds")
    with table_path.open("a", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        if write_header:
            writer.writeheader()
        for freq, nearest_known, nearest_delta in rows:
            writer.writerow(
                {
                    "event_time_local": now,
                    "iq_file": str(iq_path),
                    "center_freq_hz": f"{center_freq:.0f}",
                    "sample_rate_hz": f"{sample_rate:.0f}",
                    "detected_freq_hz": f"{freq.freq_hz:.0f}",
                    "detected_freq_mhz": f"{freq.freq_mhz:.6f}",
                    "offset_hz": f"{freq.offset_hz:.0f}",
                    "nearest_known_freq_hz": "" if nearest_known is None else f"{nearest_known:.0f}",
                    "nearest_known_delta_hz": "" if nearest_known is None else f"{nearest_delta:.0f}",
                    "frame_ratio": f"{freq.frame_ratio:.6f}",
                    "peak_db": f"{freq.peak_db:.2f}",
                    "mean_margin_db": f"{freq.mean_margin_db:.2f}",
                    "file_signal_frame_ratio": f"{metrics.signal_frame_ratio:.6f}",
                    "file_occupied_bin_ratio": f"{metrics.occupied_bin_ratio:.8f}",
                    "decision": "UNKNOWN_CANDIDATE",
                }
            )
    return len(rows)


def should_run_unknown_scan(args) -> bool:
    if not args.enable_unknown_scan:
        return False
    every_n = max(1, int(args.unknown_scan_every_n_files))
    count = getattr(should_run_unknown_scan, "_count", 0) + 1
    setattr(should_run_unknown_scan, "_count", count)
    return (count - 1) % every_n == 0


def run_unknown_frequency_scan(
    path: Path,
    args,
    center_freq: float,
    sample_rate: float,
    known_freqs: Sequence[float],
    iq: np.ndarray | None = None,
) -> int:
    if iq is None:
        iq = read_iq(
            path=str(path),
            fmt=args.input_format,
            skip_bytes=args.skip_bytes,
            sample_rate=sample_rate,
            max_seconds=args.max_seconds,
        )
    metrics = analyze_iq(
        iq=iq,
        sample_rate=sample_rate,
        center_freq=center_freq,
        fft_size=args.unknown_fft_size,
        hop_size=args.unknown_hop_size,
        dc_guard_bins=args.dc_guard_bins,
        edge_guard_bins=args.edge_guard_bins,
        peak_threshold_db=args.unknown_min_margin_db,
        strong_peak_threshold_db=max(args.strong_peak_threshold_db, args.unknown_min_margin_db),
        min_signal_frame_ratio=args.min_signal_frame_ratio,
        min_occupied_bin_ratio=args.min_occupied_bin_ratio,
        min_frequency_frame_ratio=args.unknown_min_frequency_frame_ratio,
        max_detected_freqs=max(args.unknown_max_freqs + len(known_freqs), args.unknown_max_freqs),
        ignore_freq_tolerance_hz=0.0,
    )
    written = append_unknown_frequency_rows(
        table_path_text=args.unknown_freq_table,
        iq_path=path,
        center_freq=center_freq,
        sample_rate=sample_rate,
        metrics=metrics,
        known_freqs=known_freqs,
        ignore_known_hz=args.unknown_ignore_known_hz,
        min_margin_db=args.unknown_min_margin_db,
        max_freqs=args.unknown_max_freqs,
    )
    if written:
        top = ", ".join(f"{freq.freq_hz / 1e6:.6f}MHz" for freq in metrics.detected_freqs[:args.unknown_max_freqs])
        print(f"Unknown scan: wrote {written} candidate(s); top detected={top}")
    else:
        print("Unknown scan: no unknown candidates")
    return written


def append_alarm_results(
    table_path_text: str,
    iq_path: Path,
    alarm_results: Sequence[AudioAlarmResult],
    output_files: Sequence[Path],
    channel_freqs: Sequence[float],
) -> None:
    if not table_path_text or not alarm_results:
        return

    freq_by_audio = {
        str(output_file): channel_freqs[index]
        for index, output_file in enumerate(output_files)
        if index < len(channel_freqs)
    }

    table_path = Path(table_path_text)
    if table_path.parent != Path(""):
        table_path.parent.mkdir(parents=True, exist_ok=True)

    write_header = not table_path.exists() or table_path.stat().st_size == 0
    fieldnames = [
        "event_time_local",
        "iq_file",
        "audio_file",
        "frequency_hz",
        "decision",
        "bad_windows",
        "total_windows",
        "max_consecutive_bad_windows",
        "max_prob",
    ]

    with table_path.open("a", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        if write_header:
            writer.writeheader()

        now = datetime.now().astimezone().isoformat(timespec="seconds")
        for item in alarm_results:
            writer.writerow(
                {
                    "event_time_local": now,
                    "iq_file": str(iq_path),
                    "audio_file": item.audio_path,
                    "frequency_hz": f"{freq_by_audio.get(item.audio_path, 0):.0f}",
                    "decision": "ALARM" if item.is_alarm else "NORMAL",
                    "bad_windows": item.bad_windows,
                    "total_windows": item.total_windows,
                    "max_consecutive_bad_windows": item.max_consecutive_bad_windows,
                    "max_prob": f"{item.max_prob:.6f}",
                }
            )


def append_alarm_window_results(
    table_path_text: str,
    iq_path: Path,
    alarm_results: Sequence[AudioAlarmResult],
    output_files: Sequence[Path],
    channel_freqs: Sequence[float],
) -> None:
    if not table_path_text or not alarm_results:
        return

    freq_by_audio = {
        str(output_file): channel_freqs[index]
        for index, output_file in enumerate(output_files)
        if index < len(channel_freqs)
    }

    table_path = Path(table_path_text)
    if table_path.parent != Path(""):
        table_path.parent.mkdir(parents=True, exist_ok=True)

    write_header = not table_path.exists() or table_path.stat().st_size == 0
    fieldnames = [
        "event_time_local",
        "iq_file",
        "audio_file",
        "frequency_hz",
        "window_index",
        "window_start_sec",
        "window_end_sec",
        "window_prob",
        "window_alarm",
        "segment_bad",
        "segment_bad_windows",
        "segment_total_windows",
        "segment_max_consecutive_bad_windows",
        "segment_max_prob",
        "decision",
    ]

    now = datetime.now().astimezone().isoformat(timespec="seconds")
    with table_path.open("a", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        if write_header:
            writer.writeheader()

        for item in alarm_results:
            frequency_hz = freq_by_audio.get(item.audio_path, 0.0)
            segment_bad = "1" if item.is_alarm else "0"
            decision = "ALARM" if item.is_alarm else "NORMAL"
            for index, window in enumerate(item.windows, start=1):
                writer.writerow(
                    {
                        "event_time_local": now,
                        "iq_file": str(iq_path),
                        "audio_file": item.audio_path,
                        "frequency_hz": f"{float(frequency_hz):.0f}",
                        "window_index": index,
                        "window_start_sec": f"{window.start_sec:.3f}",
                        "window_end_sec": f"{window.end_sec:.3f}",
                        "window_prob": f"{window.prob:.6f}",
                        "window_alarm": "1" if window.is_alarm else "0",
                        "segment_bad": segment_bad,
                        "segment_bad_windows": item.bad_windows,
                        "segment_total_windows": item.total_windows,
                        "segment_max_consecutive_bad_windows": item.max_consecutive_bad_windows,
                        "segment_max_prob": f"{item.max_prob:.6f}",
                        "decision": decision,
                    }
                )


def update_cross_iq_alarm_state(
    table_path_text: str,
    iq_path: Path,
    alarm_results: Sequence[AudioAlarmResult],
    output_files: Sequence[Path],
    channel_freqs: Sequence[float],
    window_files: int,
    bad_ratio: float,
) -> list[dict]:
    if not table_path_text or not alarm_results:
        return []

    window_files = max(1, int(window_files))
    bad_ratio = min(1.0, max(0.0, float(bad_ratio)))
    metadata = load_iq_metadata(iq_path)
    band_name, band_window_index, band_window_count, band_label = _band_identity_from_metadata(iq_path)
    if band_window_count <= 0:
        band_window_count = window_files
    threshold = max(1, int(math.ceil(band_window_count * bad_ratio)))
    freq_by_audio = {
        str(output_file): channel_freqs[index]
        for index, output_file in enumerate(output_files)
        if index < len(channel_freqs)
    }

    table_path = Path(table_path_text)
    if table_path.parent != Path(""):
        table_path.parent.mkdir(parents=True, exist_ok=True)

    write_header = not table_path.exists() or table_path.stat().st_size == 0
    fieldnames = [
        "event_time_local",
        "iq_file",
        "audio_file",
        "frequency_hz",
        "band_name",
        "band_window_index",
        "band_window_count",
        "band_bad_windows",
        "band_total_windows",
        "band_alarm_threshold",
        "band_alarm_in_round",
        "segment_bad",
        "bad_windows",
        "total_windows",
        "max_prob",
        "window_files",
        "bad_ratio",
        "decision",
        "triggered",
    ]

    rows = []
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    with table_path.open("a", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        if write_header:
            writer.writeheader()

        if band_window_index <= 1:
            prefix = f"{band_name}:"
            stale_keys = [key for key in CROSS_IQ_ALARM_STATE if key.startswith(prefix)]
            for key in stale_keys:
                CROSS_IQ_ALARM_STATE.pop(key, None)

        for item in alarm_results:
            freq = freq_by_audio.get(item.audio_path, 0.0)
            freq_key = int(round(freq))
            segment_bad = item.bad_windows > 0
            state_key = f"{band_name}:{freq_key}"
            state = CROSS_IQ_ALARM_STATE.get(state_key)
            if state is None or state.get("band_window_count") != band_window_count:
                state = {
                    "band_name": band_name,
                    "band_window_count": band_window_count,
                    "bad_windows": 0,
                    "total_windows": 0,
                    "alarm_in_round": False,
                    "triggered_in_round": False,
                }
                CROSS_IQ_ALARM_STATE[state_key] = state

            total_windows_count = int(state.get("total_windows", 0)) + 1
            bad_windows_count = int(state.get("bad_windows", 0)) + (1 if segment_bad else 0)
            state["total_windows"] = total_windows_count
            state["bad_windows"] = bad_windows_count
            reached_threshold = bad_windows_count >= threshold
            if reached_threshold:
                state["alarm_in_round"] = True
            triggered = reached_threshold and not bool(state.get("triggered_in_round"))
            if triggered:
                state["triggered_in_round"] = True
            state["band_window_index"] = band_window_index
            state["band_label"] = band_label
            decision = "ALARM" if state.get("alarm_in_round") else "NORMAL"
            row = {
                "event_time_local": now,
                "iq_file": str(iq_path),
                "audio_file": item.audio_path,
                "frequency_hz": f"{freq:.0f}",
                "band_name": band_name,
                "band_window_index": band_window_index,
                "band_window_count": band_window_count,
                "band_bad_windows": bad_windows_count,
                "band_total_windows": total_windows_count,
                "band_alarm_threshold": threshold,
                "band_alarm_in_round": "1" if state.get("alarm_in_round") else "0",
                "segment_bad": "1" if segment_bad else "0",
                "bad_windows": bad_windows_count,
                "total_windows": total_windows_count,
                "max_prob": f"{item.max_prob:.6f}",
                "window_files": window_files,
                "bad_ratio": f"{bad_ratio:.3f}",
                "decision": decision,
                "triggered": "1" if triggered else "0",
            }
            writer.writerow(row)
            rows.append(row)

        if band_window_count > 0 and band_window_index >= band_window_count:
            prefix = f"{band_name}:"
            stale_keys = [key for key in CROSS_IQ_ALARM_STATE if key.startswith(prefix)]
            for key in stale_keys:
                CROSS_IQ_ALARM_STATE.pop(key, None)
    return rows


def build_cross_iq_alarm_event_payload(
    path: Path,
    args,
    center_freq: float,
    sample_rate: float,
    rows: Sequence[dict],
) -> dict:
    now = datetime.now().astimezone()
    triggered_rows = [row for row in rows if str(row.get("triggered", "")) == "1"]
    return {
        "event_type": "cross_iq_audio_alarm",
        "event_time_local": now.isoformat(timespec="seconds"),
        "event_time_text": now.strftime("%Y-%m-%d %H:%M:%S"),
        "event_time_epoch": time.time(),
        "site_id": args.alarm_site_id,
        "device_id": args.alarm_device_id,
        "iq_file": str(path),
        "center_freq_hz": center_freq,
        "sample_rate_hz": sample_rate,
        "cross_iq_window_files": args.cross_iq_window_files,
        "cross_iq_bad_ratio": args.cross_iq_bad_ratio,
        "alarm_channels": triggered_rows,
        "location": build_location_payload(args),
    }


def parse_optional_float(text: str) -> float | None:
    if text is None or str(text).strip() == "":
        return None
    return float(str(text).strip())


def build_location_payload(args) -> dict:
    latitude = parse_optional_float(args.alarm_latitude)
    longitude = parse_optional_float(args.alarm_longitude)
    location = {}

    if args.alarm_location_label:
        location["label"] = args.alarm_location_label

    if latitude is not None and longitude is not None:
        location.update(
            {
                "latitude": latitude,
                "longitude": longitude,
                "source": "manual",
            }
        )
        return location

    if not args.alarm_use_ip_location:
        return location

    try:
        with request.urlopen("https://ipapi.co/json/", timeout=args.alarm_upload_timeout_sec) as response:
            data = json.loads(response.read().decode("utf-8"))
        location.update(
            {
                "latitude": data.get("latitude"),
                "longitude": data.get("longitude"),
                "city": data.get("city"),
                "region": data.get("region"),
                "country": data.get("country_name"),
                "source": "ipapi.co",
            }
        )
    except Exception as exc:
        location["source"] = "ip_lookup_failed"
        location["error"] = str(exc)

    return location


def build_alarm_event_payload(
    path: Path,
    args,
    center_freq: float,
    sample_rate: float,
    detected_freqs: Sequence[float],
    output_files: Sequence[Path],
    alarm_results: Sequence[AudioAlarmResult],
) -> dict:
    now = datetime.now().astimezone()
    channel_freqs = dedupe_preserve_order(detected_freqs)
    freq_by_audio = {
        str(output_file): channel_freqs[index]
        for index, output_file in enumerate(output_files)
        if index < len(channel_freqs)
    }

    alarm_channels = []
    for result in alarm_results:
        if not result.is_alarm:
            continue
        alarm_channels.append(
            {
                "frequency_hz": freq_by_audio.get(result.audio_path),
                "audio_file": result.audio_path,
                "bad_windows": result.bad_windows,
                "total_windows": result.total_windows,
                "max_consecutive_bad_windows": result.max_consecutive_bad_windows,
                "max_prob": result.max_prob,
            }
        )

    return {
        "event_type": "yamnet_audio_alarm",
        "event_time_local": now.isoformat(timespec="seconds"),
        "event_time_text": now.strftime("%Y-%m-%d %H:%M:%S"),
        "event_time_epoch": time.time(),
        "site_id": args.alarm_site_id,
        "device_id": args.alarm_device_id,
        "iq_file": str(path),
        "center_freq_hz": center_freq,
        "sample_rate_hz": sample_rate,
        "detected_freqs_hz": [int(round(freq)) for freq in detected_freqs],
        "alarm_channels": alarm_channels,
        "location": build_location_payload(args),
    }


def upload_alarm_event(payload: dict, args) -> bool:
    if not args.alarm_upload_url:
        print("Alarm event upload skipped: ALARM_UPLOAD_URL is empty.")
        return False

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
    }
    if args.alarm_upload_token:
        headers["Authorization"] = f"Bearer {args.alarm_upload_token}"

    http_request = request.Request(
        args.alarm_upload_url,
        data=body,
        headers=headers,
        method="POST",
    )

    try:
        with request.urlopen(http_request, timeout=args.alarm_upload_timeout_sec) as response:
            response.read()
        print(f"Alarm event uploaded: {args.alarm_upload_url}")
        return True
    except URLError as exc:
        print(f"Alarm event upload failed: {exc}")
    except Exception as exc:
        print(f"Alarm event upload failed: {exc}")

    return False


def demodulate_detected_frequencies(path: Path, args, center_freq: float, sample_rate: float, detected_freqs: Sequence[float]) -> List[Path]:
    channel_freqs = dedupe_preserve_order(detected_freqs)
    if not channel_freqs:
        return []

    validate_channels(center_freq, sample_rate, channel_freqs)
    iq = read_iq(
        path=str(path),
        fmt=args.input_format,
        skip_bytes=args.skip_bytes,
        sample_rate=sample_rate,
        max_seconds=args.max_seconds,
    )

    audios, effective_audio_rate = demodulate_multi(
        iq=iq,
        sample_rate=sample_rate,
        center_freq=center_freq,
        channel_freqs=channel_freqs,
        audio_rate=args.audio_rate,
        fft_size=args.demod_fft_size,
        ampfactor=args.ampfactor,
        method=args.demod_method,
        bandwidth=args.demod_bandwidth,
        decim=args.demod_decim,
        decim_method=args.demod_decim_method,
        demod_workers=args.demod_workers,
    )

    output_subdir = make_output_subdir(args.output_dir, path)
    output_paths = []

    print(f"Demod method: {args.demod_method}")
    print(f"Demod output audio rate: {effective_audio_rate:.3f} Hz")
    for freq in channel_freqs:
        audio = audios[freq]
        label = safe_freq_label(freq)
        output_path = output_subdir / f"{args.prefix}_{label}MHz.wav"
        write_wav(output_path, audio, effective_audio_rate)
        output_paths.append(output_path)
        print(f"Wrote {output_path}  channel={freq:.0f} Hz  offset={freq - center_freq:.0f} Hz")

    return output_paths


def build_alarm_detector(args) -> YAMNetAlarmDetector:
    return YAMNetAlarmDetector(
        AlarmConfig(
            yamnet_path=args.yamnet_path,
            model_path=args.alarm_model_path,
            sample_rate=args.alarm_sample_rate,
            window_seconds=args.alarm_window_seconds,
            step_seconds=args.alarm_step_seconds,
            frame_thresh=args.alarm_frame_thresh,
            min_bad_windows=args.alarm_min_bad_windows,
            min_consecutive_bad_windows=args.alarm_min_consecutive_bad_windows,
        )
    )


def force_bad_test_results(results: Sequence[AudioAlarmResult]) -> List[AudioAlarmResult]:
    forced = []
    for result in results:
        windows = [
            WindowPrediction(
                start_sec=window.start_sec,
                end_sec=window.end_sec,
                prob=max(0.99, window.prob),
                is_alarm=True,
            )
            for window in result.windows
        ]
        total_windows = max(1, result.total_windows, len(windows))
        forced.append(
            AudioAlarmResult(
                audio_path=result.audio_path,
                is_alarm=True,
                bad_windows=total_windows,
                total_windows=total_windows,
                max_consecutive_bad_windows=total_windows,
                max_prob=max(0.99, result.max_prob),
                windows=windows,
            )
        )
    return forced


def force_normal_test_results(results: Sequence[AudioAlarmResult]) -> List[AudioAlarmResult]:
    forced = []
    for result in results:
        windows = [
            WindowPrediction(
                start_sec=window.start_sec,
                end_sec=window.end_sec,
                prob=min(0.01, window.prob),
                is_alarm=False,
            )
            for window in result.windows
        ]
        total_windows = max(1, result.total_windows, len(windows))
        forced.append(
            AudioAlarmResult(
                audio_path=result.audio_path,
                is_alarm=False,
                bad_windows=0,
                total_windows=total_windows,
                max_consecutive_bad_windows=0,
                max_prob=min(0.01, result.max_prob),
                windows=windows,
            )
        )
    return forced


def test_window_pattern_override(path: Path, args) -> bool | None:
    raw_pattern = str(getattr(args, "test_force_window_pattern", "") or "").strip()
    if not raw_pattern:
        return None

    tokens = [token.strip().upper() for token in raw_pattern.split(",") if token.strip()]
    if not tokens:
        return None

    bad_tokens = {"BAD", "ALARM", "1", "TRUE"}
    normal_tokens = {"NORMAL", "GOOD", "0", "FALSE"}
    invalid_tokens = [token for token in tokens if token not in bad_tokens | normal_tokens]
    if invalid_tokens:
        print(f"TEST ONLY: ignored invalid window pattern: {raw_pattern}")
        return None

    _band_name, window_index, _window_count, _band_label = _band_identity_from_metadata(path)
    if window_index <= 0:
        print("TEST ONLY: window pattern skipped because band_window_index is unavailable")
        return None

    token = tokens[(window_index - 1) % len(tokens)]
    return token in bad_tokens


def run_local_alarm_classification(
    path: Path,
    args,
    center_freq: float,
    sample_rate: float,
    detected_freqs: Sequence[float],
    output_files: Sequence[Path],
    detector: YAMNetAlarmDetector | None,
) -> List[AudioAlarmResult]:
    if not args.enable_yamnet_alert or not output_files:
        return []

    if detector is None:
        raise ValueError("YAMNet alarm detector is not initialized.")

    results = []
    for output_file in output_files:
        result = detector.analyze_file(str(output_file))
        decision = "ALARM" if result.is_alarm else "NORMAL"
        print(
            f"YAMNet result: {Path(result.audio_path).name} | "
            f"{decision} | bad={result.bad_windows}/{result.total_windows} | "
            f"max_consecutive={result.max_consecutive_bad_windows} | "
            f"max_prob={result.max_prob:.3f}"
        )
        results.append(result)

    pattern_override = test_window_pattern_override(path, args)
    force_bad_for_this_iq = pattern_override is True
    test_mode = ""
    if pattern_override is True:
        results = force_bad_test_results(results)
        test_mode = "window_pattern"
        print("TEST ONLY: forced YAMNet result to Bad for this band window")
    elif pattern_override is False:
        results = force_normal_test_results(results)
        test_mode = "window_pattern"
        print("TEST ONLY: forced YAMNet result to Normal for this band window")
    elif args.test_force_bad_iq_files > 0:
        force_bad_for_this_iq = True
        args.test_force_bad_iq_files -= 1
        results = force_bad_test_results(results)
        test_mode = "force_bad_iq"
        print(
            "TEST ONLY: forced YAMNet result to Bad for this IQ file; "
            f"remaining={args.test_force_bad_iq_files}"
        )

    channel_freqs = dedupe_preserve_order(detected_freqs)
    append_alarm_results(args.alarm_table, path, results, output_files, channel_freqs)
    append_alarm_window_results(args.alarm_window_table, path, results, output_files, channel_freqs)
    cross_rows = []
    if args.enable_cross_iq_alarm:
        cross_rows = update_cross_iq_alarm_state(
            table_path_text=args.cross_iq_table,
            iq_path=path,
            alarm_results=results,
            output_files=output_files,
            channel_freqs=channel_freqs,
            window_files=args.cross_iq_window_files,
            bad_ratio=args.cross_iq_bad_ratio,
        )
        for row in cross_rows:
            print(
                "Cross-IQ alarm state: "
                f"freq={row['frequency_hz']} "
                f"segment_bad={row['segment_bad']} "
                f"band={row.get('band_name', '')} "
                f"window={row.get('band_window_index', 0)}/{row.get('band_window_count', 0)} "
                f"bad={row.get('band_bad_windows', 0)}/{row.get('band_alarm_threshold', 0)} "
                f"decision={row['decision']} "
                f"triggered={row['triggered']}"
            )

    any_audio_alarm = any(item.is_alarm for item in results)
    any_cross_alarm = any(str(row.get("triggered", "")) == "1" for row in cross_rows)
    final_alarm = any_cross_alarm if args.enable_cross_iq_alarm else any_audio_alarm
    if args.popup_result:
        title = "Local Audio Alarm" if final_alarm else "Local Audio Normal"
        show_local_popup(
            title=title,
            message=format_alarm_summary(str(path), results),
            is_alarm=final_alarm,
            timeout_sec=args.popup_timeout_sec,
        )

    if any_audio_alarm and not args.enable_cross_iq_alarm:
        payload = build_alarm_event_payload(
            path=path,
            args=args,
            center_freq=center_freq,
            sample_rate=sample_rate,
            detected_freqs=detected_freqs,
            output_files=output_files,
            alarm_results=results,
        )
        if test_mode:
            payload.update({"test_only": True, "test_mode": test_mode})
        payload["artifact"] = create_iq_artifact(path, args.alarm_artifact_dir, payload)
        upload_alarm_event(payload, args)

    if any_cross_alarm:
        payload = build_cross_iq_alarm_event_payload(
            path=path,
            args=args,
            center_freq=center_freq,
            sample_rate=sample_rate,
            rows=cross_rows,
        )
        if test_mode:
            payload.update({"test_only": True, "test_mode": test_mode})
        payload["artifact"] = create_iq_artifact(path, args.alarm_artifact_dir, payload)
        upload_alarm_event(payload, args)

    return results


def process_one_iq_file(path: Path, args, detector: YAMNetAlarmDetector | None) -> ProcessOutcome | None:
    center_freq, sample_rate = resolve_rf_params(
        path=path,
        fallback_center_freq=args.center_freq,
        fallback_sample_rate=args.sample_rate,
        parse_filename=args.parse_rf_from_filename,
    )

    print("=" * 80)
    print(f"Processing IQ file: {path}")
    print(f"RF params: center_freq={center_freq:.0f} Hz, sample_rate={sample_rate:.0f} Hz")

    band_mode = load_band_mode(path)
    if band_mode == "auto":
        print("Band mode: auto, using full-band signal detection")
        iq_for_judge = read_iq(
            path=str(path),
            fmt=args.input_format,
            skip_bytes=args.skip_bytes,
            sample_rate=sample_rate,
            max_seconds=args.max_seconds,
        )
        metrics = analyze_iq(
            iq=iq_for_judge,
            sample_rate=sample_rate,
            center_freq=center_freq,
            fft_size=args.judge_fft_size,
            hop_size=args.judge_hop_size,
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

        if not metrics.keep:
            append_pipeline_result(
                table_path_text=args.result_table,
                iq_path=path,
                decision="NO_SIGNAL",
                center_freq=center_freq,
                sample_rate=sample_rate,
                detected_freqs=[],
                output_files=[],
                note="Auto band judged as no signal; AM demod skipped.",
            )
            if args.delete_no_signal:
                maybe_delete_no_signal(path, args.delete_no_signal, metrics.keep)
            else:
                maybe_move_no_signal(path, args.move_no_signal, metrics.keep)
            return None

        detected_freqs = [freq.freq_hz for freq in metrics.detected_freqs]
        output_files = demodulate_detected_frequencies(path, args, center_freq, sample_rate, detected_freqs)
        alarm_results = run_local_alarm_classification(
            path=path,
            args=args,
            center_freq=center_freq,
            sample_rate=sample_rate,
            detected_freqs=detected_freqs,
            output_files=output_files,
            detector=detector,
        )
        append_pipeline_result(
            table_path_text=args.result_table,
            iq_path=path,
            decision="KEEP",
            center_freq=center_freq,
            sample_rate=sample_rate,
            detected_freqs=detected_freqs,
            output_files=output_files,
            note="Auto band AM demod completed." if output_files else "Auto band produced no output file.",
        )
        return ProcessOutcome(
            center_freq=center_freq,
            sample_rate=sample_rate,
            detected_freqs=detected_freqs,
            output_files=output_files,
            alarm_results=alarm_results,
        )

    fixed_channels_all = parse_fixed_channels(load_fixed_channels_text(args))
    fixed_channels = filter_channels_in_band(fixed_channels_all, center_freq, sample_rate)
    run_unknown_scan_now = should_run_unknown_scan(args)
    if fixed_channels:
        if len(fixed_channels) != len(fixed_channels_all):
            skipped = [freq for freq in fixed_channels_all if freq not in fixed_channels]
            print(f"Fixed channels in this RF window: {', '.join(f'{freq:.0f}' for freq in fixed_channels)}")
            print(f"Skipped out-of-band fixed channels: {', '.join(f'{freq:.0f}' for freq in skipped)}")
        else:
            print(f"Fixed channels: {', '.join(f'{freq:.0f}' for freq in fixed_channels)}")
        energy_keep = True
        energy_ratio = ""
        iq_for_energy = None

        if args.fixed_energy_check:
            iq_for_energy = read_iq(
                path=str(path),
                fmt=args.input_format,
                skip_bytes=args.skip_bytes,
                sample_rate=sample_rate,
                max_seconds=args.max_seconds,
            )
            energy_keep, ratio = fixed_channel_energy_keep(
                iq=iq_for_energy,
                center_freq=center_freq,
                sample_rate=sample_rate,
                channel_freqs=fixed_channels,
                fft_size=args.fixed_energy_fft_size,
                hop_size=args.fixed_energy_hop_size,
                threshold_db=args.fixed_energy_threshold_db,
                min_signal_ratio=args.fixed_energy_min_signal_ratio,
            )
            energy_ratio = f"{ratio:.6f}"
            print(f"Fixed energy check: {'KEEP' if energy_keep else 'NO_SIGNAL'} ratio={ratio:.6f}")

        if run_unknown_scan_now:
            run_unknown_frequency_scan(
                path=path,
                args=args,
                center_freq=center_freq,
                sample_rate=sample_rate,
                known_freqs=fixed_channels_all,
                iq=iq_for_energy,
            )

        if not energy_keep:
            append_pipeline_result(
                table_path_text=args.result_table,
                iq_path=path,
                decision="NO_SIGNAL",
                center_freq=center_freq,
                sample_rate=sample_rate,
                detected_freqs=[],
                output_files=[],
                note=f"Fixed-channel energy check no signal; ratio={energy_ratio}.",
            )
            if args.delete_no_signal:
                maybe_delete_no_signal(path, args.delete_no_signal, False)
            else:
                maybe_move_no_signal(path, args.move_no_signal, False)
            return None

        output_files = demodulate_detected_frequencies(path, args, center_freq, sample_rate, fixed_channels)
        alarm_results = run_local_alarm_classification(
            path=path,
            args=args,
            center_freq=center_freq,
            sample_rate=sample_rate,
            detected_freqs=fixed_channels,
            output_files=output_files,
            detector=detector,
        )
        append_pipeline_result(
            table_path_text=args.result_table,
            iq_path=path,
            decision="KEEP",
            center_freq=center_freq,
            sample_rate=sample_rate,
            detected_freqs=fixed_channels,
            output_files=output_files,
            note=f"Fixed-channel demod completed; energy_ratio={energy_ratio}." if energy_ratio else "Fixed-channel demod completed.",
        )
        return ProcessOutcome(
            center_freq=center_freq,
            sample_rate=sample_rate,
            detected_freqs=list(fixed_channels),
            output_files=output_files,
            alarm_results=alarm_results,
        )

    if fixed_channels_all:
        if run_unknown_scan_now:
            print("No fixed channels fall inside this RF window; treating as auto-detect RF window.")
            run_unknown_frequency_scan(
                path=path,
                args=args,
                center_freq=center_freq,
                sample_rate=sample_rate,
                known_freqs=fixed_channels_all,
            )
        else:
            print("No fixed channels fall inside this RF window; treating as NO_SIGNAL.")
            append_pipeline_result(
                table_path_text=args.result_table,
                iq_path=path,
                decision="NO_SIGNAL",
                center_freq=center_freq,
                sample_rate=sample_rate,
                detected_freqs=[],
                output_files=[],
                note="No configured fixed channel inside this IQ capture window.",
            )
            if args.delete_no_signal:
                maybe_delete_no_signal(path, args.delete_no_signal, False)
            else:
                maybe_move_no_signal(path, args.move_no_signal, False)
            return None

    iq_for_judge = read_iq(
        path=str(path),
        fmt=args.input_format,
        skip_bytes=args.skip_bytes,
        sample_rate=sample_rate,
        max_seconds=args.max_seconds,
    )
    metrics = analyze_iq(
        iq=iq_for_judge,
        sample_rate=sample_rate,
        center_freq=center_freq,
        fft_size=args.judge_fft_size,
        hop_size=args.judge_hop_size,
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

    if not metrics.keep:
        append_pipeline_result(
            table_path_text=args.result_table,
            iq_path=path,
            decision="NO_SIGNAL",
            center_freq=center_freq,
            sample_rate=sample_rate,
            detected_freqs=[],
            output_files=[],
            note="Judged as no signal; AM demod skipped.",
        )
        if args.delete_no_signal:
            maybe_delete_no_signal(path, args.delete_no_signal, metrics.keep)
        else:
            maybe_move_no_signal(path, args.move_no_signal, metrics.keep)
        return None

    detected_freqs = [freq.freq_hz for freq in metrics.detected_freqs]
    output_files = demodulate_detected_frequencies(path, args, center_freq, sample_rate, detected_freqs)
    alarm_results = run_local_alarm_classification(
        path=path,
        args=args,
        center_freq=center_freq,
        sample_rate=sample_rate,
        detected_freqs=detected_freqs,
        output_files=output_files,
        detector=detector,
    )
    append_pipeline_result(
        table_path_text=args.result_table,
        iq_path=path,
        decision="KEEP",
        center_freq=center_freq,
        sample_rate=sample_rate,
        detected_freqs=detected_freqs,
        output_files=output_files,
        note="AM demod completed." if output_files else "No output file was written.",
    )
    return ProcessOutcome(
        center_freq=center_freq,
        sample_rate=sample_rate,
        detected_freqs=detected_freqs,
        output_files=output_files,
        alarm_results=alarm_results,
    )


def iter_target_files(input_path: Path, pattern: str, recursive: bool) -> Iterable[Path]:
    yield from iter_iq_files(input_path, pattern, recursive)


def estimate_iq_ready_epoch(path: Path, fallback_epoch: float | None = None) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return time.time() if fallback_epoch is None else fallback_epoch


def pipeline_metric_result(outcome: ProcessOutcome | None) -> str:
    if outcome is None:
        return "NO_SIGNAL"
    if any(item.is_alarm for item in outcome.alarm_results):
        return "ALARM"
    return "NORMAL"


def log_pipeline_metric(path: Path, queue_wait_ms: int, process_ms: int, result: str) -> None:
    PIPELINE_METRIC_STATS.add(queue_wait_ms, process_ms)
    print("[PIPELINE_METRIC]")
    print(f"iq_file={path.name}")
    print(f"queue_wait_ms={queue_wait_ms}")
    print(f"process_ms={process_ms}")
    print(f"result={result}")
    print(
        "[PIPELINE_METRIC_SUMMARY] "
        f"count={PIPELINE_METRIC_STATS.count} "
        f"avg_queue_wait_ms={PIPELINE_METRIC_STATS.avg_queue_wait_ms} "
        f"max_queue_wait_ms={PIPELINE_METRIC_STATS.max_queue_wait_ms} "
        f"avg_process_ms={PIPELINE_METRIC_STATS.avg_process_ms} "
        f"max_process_ms={PIPELINE_METRIC_STATS.max_process_ms}"
    )


def process_iq_file_with_metrics(
    path: Path,
    args,
    detector: YAMNetAlarmDetector | None,
    ready_epoch: float | None = None,
) -> ProcessOutcome | None:
    process_start_epoch = time.time()
    process_started = time.perf_counter()
    result = "ERROR"
    try:
        outcome = process_one_iq_file(path, args, detector)
        result = pipeline_metric_result(outcome)
        return outcome
    except FileNotFoundError:
        result = "MISSING"
        print(f"File was already handled or removed by another watcher: {path}")
        return None
    except Exception as exc:
        print("=" * 80)
        print(f"File: {path}")
        print("Decision: ERROR")
        print(f"Reason: {exc}")
        append_pipeline_result(
            table_path_text=args.result_table,
            iq_path=path,
            decision="ERROR",
            center_freq=args.center_freq,
            sample_rate=args.sample_rate,
            detected_freqs=[],
            output_files=[],
            note=str(exc),
        )
        return None
    finally:
        if result != "MISSING":
            ready_time = estimate_iq_ready_epoch(path, ready_epoch)
            queue_wait_ms = max(0, int(round((process_start_epoch - ready_time) * 1000)))
            process_ms = max(0, int(round((time.perf_counter() - process_started) * 1000)))
            log_pipeline_metric(path, queue_wait_ms, process_ms, result)


def watch_folder(input_path: Path, args, detector: YAMNetAlarmDetector | None) -> None:
    if not input_path.is_dir():
        raise ValueError("--watch requires --input to be a directory.")

    seen = set()
    if args.ignore_existing:
        seen.update(path.resolve() for path in iter_target_files(input_path, args.pattern, args.recursive))
        print(f"Ignoring {len(seen)} existing IQ file(s).")

    print(f"Watching folder: {input_path}")
    print(f"Pattern: {args.pattern}")
    print("Press Ctrl+C to stop.")

    while True:
        try:
            for path in list(iter_target_files(input_path, args.pattern, args.recursive)):
                key = path.resolve()
                if key in seen:
                    continue

                print("=" * 80)
                print(f"New IQ file detected: {path}")
                if not wait_file_ready(path, args.ready_checks, args.ready_check_interval_sec):
                    print(f"File disappeared before it became ready: {path}")
                    seen.add(key)
                    continue

                ready_epoch = estimate_iq_ready_epoch(path)
                process_iq_file_with_metrics(path, args, detector, ready_epoch=ready_epoch)
                seen.add(key)

            time.sleep(args.watch_interval_sec)
        except KeyboardInterrupt:
            print("Watch stopped by user.")
            return


def warmup_demodulation_pipeline(args, keep_audio: bool) -> Path | None:
    started = time.perf_counter()
    sample_rate = float(args.sample_rate)
    center_freq = float(args.center_freq)
    channels = filter_channels_in_band(parse_fixed_channels(args.fixed_channels), center_freq, sample_rate)
    if not channels:
        channels = [center_freq]

    duration = max(0.05, min(float(args.warmup_seconds), 1.0))
    sample_count = max(int(sample_rate * duration), int(args.demod_decim) * 4)
    t = np.arange(sample_count, dtype=np.float32) / np.float32(sample_rate)
    offset = float(channels[0] - center_freq)
    envelope = 1.0 + 0.10 * np.sin(2.0 * np.pi * 1000.0 * t)
    carrier = np.exp(1j * (2.0 * np.pi * offset * t))
    iq = (0.15 * envelope * carrier).astype(np.complex64)

    validate_channels(center_freq, sample_rate, list(channels))
    audios, effective_audio_rate = demodulate_multi(
        iq=iq,
        sample_rate=sample_rate,
        center_freq=center_freq,
        channel_freqs=list(channels[:1]),
        audio_rate=args.audio_rate,
        fft_size=args.demod_fft_size,
        ampfactor=args.ampfactor,
        method=args.demod_method,
        bandwidth=args.demod_bandwidth,
        decim=args.demod_decim,
        decim_method=args.demod_decim_method,
    )

    warmup_path = None
    if keep_audio:
        warmup_dir = Path(args.output_dir) / ".warmup"
        warmup_path = warmup_dir / "pipeline_warmup.wav"
        write_wav(warmup_path, audios[channels[0]], effective_audio_rate)

    print(
        "Demodulation pipeline warmup complete, "
        f"channels={len(channels[:1])}, samples={sample_count}, "
        f"elapsed={time.perf_counter() - started:.3f}s"
    )
    return warmup_path


def warmup_alarm_analysis(detector: YAMNetAlarmDetector, warmup_path: Path) -> None:
    started = time.perf_counter()
    try:
        detector.analyze_file(str(warmup_path))
    finally:
        try:
            warmup_path.unlink()
        except OSError:
            pass
    print(f"Alarm analysis warmup complete, elapsed={time.perf_counter() - started:.3f}s")


def main():
    args = parse_args()
    if args.move_no_signal and args.delete_no_signal:
        raise ValueError("Use either --move-no-signal or --delete-no-signal, not both.")

    clear_csv_if_needed(args.result_table, args.clear_result_table)
    clear_csv_if_needed(args.freq_table, args.clear_freq_table)
    clear_csv_if_needed(args.unknown_freq_table, args.clear_unknown_freq_table)
    clear_csv_if_needed(args.alarm_table, args.clear_alarm_table)
    clear_csv_if_needed(args.alarm_window_table, args.clear_alarm_window_table)
    clear_csv_if_needed(args.cross_iq_table, args.clear_cross_iq_table)

    detector = build_alarm_detector(args) if args.enable_yamnet_alert else None
    warmup_audio_path: Path | None = None
    with ThreadPoolExecutor(max_workers=2) as executor:
        demod_future = None
        if args.warmup_pipeline_on_start:
            print("Warming up demodulation pipeline before IQ processing...")
            keep_audio = (
                detector is not None
                and args.enable_yamnet_alert
                and args.warmup_alarm_analysis_on_start
            )
            demod_future = executor.submit(warmup_demodulation_pipeline, args, keep_audio)

        if detector is not None and args.warmup_yamnet_on_start:
            started = time.perf_counter()
            print("Warming up YAMNet/alarm models before IQ processing...")
            detector.ensure_loaded()
            print(f"YAMNet/alarm warmup complete, elapsed={time.perf_counter() - started:.3f}s")

        if demod_future is not None:
            warmup_audio_path = demod_future.result()

    if (
        detector is not None
        and args.enable_yamnet_alert
        and args.warmup_alarm_analysis_on_start
        and warmup_audio_path is not None
    ):
        print("Warming up alarm analysis path before IQ processing...")
        warmup_alarm_analysis(detector, warmup_audio_path)

    print("PIPELINE_READY")

    input_path = Path(args.input)
    if args.watch:
        watch_folder(input_path, args, detector)
        return

    files = list(iter_target_files(input_path, args.pattern, args.recursive))
    if not files:
        raise FileNotFoundError(f"No IQ files matched: {input_path}")

    print(f"Found {len(files)} IQ file(s).")
    for path in files:
        process_iq_file_with_metrics(path, args, detector)


if __name__ == "__main__":
    main()

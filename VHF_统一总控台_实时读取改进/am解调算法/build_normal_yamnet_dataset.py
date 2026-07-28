# -*- coding: utf-8 -*-
"""
Build a YAMNet normal-class dataset from captured rtl_sdr IQ files.

The script reuses the current monitoring pipeline pieces:
1. read cu8 IQ captured by Linux/auto_sdr_run.sh;
2. judge whether the IQ contains usable VHF AM signals;
3. demodulate detected channels with the rtl-airband-style AM demodulator;
4. slice demodulated WAV audio into 2-second normal samples.

No alarm model is loaded here. Everything written by this script is labelled
normal, including real calls and ordinary background/no-signal audio that you
choose to keep.
"""

from __future__ import annotations

import argparse
import csv
import re
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np
import soundfile as sf


THIS_DIR = Path(__file__).resolve().parent
ROOT_DIR = THIS_DIR.parent

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from iq_signal_judge import (  # noqa: E402
    analyze_iq,
    append_frequency_table,
    iter_iq_files,
    print_metrics,
    resolve_rf_params,
    sidecar_metadata_paths,
    unique_target_path,
    wait_file_ready,
)
from multi_channel_am_demod import (  # noqa: E402
    demodulate_multi,
    read_iq,
    safe_freq_label,
    validate_channels,
    write_wav,
)


DEFAULT_INPUT = r"\\192.168.88.100\airband"
DEFAULT_DATASET_ROOT = str(THIS_DIR / "yamnet_normal_dataset")
DEFAULT_DEMOD_DIR = str(THIS_DIR / "normal_dataset_demod_wav")
DEFAULT_METADATA_CSV = str(THIS_DIR / "normal_dataset_metadata.csv")
DEFAULT_FREQ_TABLE = str(THIS_DIR / "normal_dataset_detected_freqs.csv")


@dataclass(frozen=True)
class ClipRow:
    iq_file: str
    decision: str
    center_freq_hz: float
    sample_rate_hz: float
    channel_freq_hz: float
    source_wav: str
    clip_wav: str
    clip_index: int
    start_sec: float
    end_sec: float
    duration_sec: float
    audio_sample_rate: int
    label: str
    source_kind: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Demodulate captured IQ and build a YAMNet normal/ dataset."
    )
    parser.add_argument("--input", default=DEFAULT_INPUT, help="IQ file or directory")
    parser.add_argument("--pattern", default="*.iq", help="Pattern when input is a directory")
    parser.add_argument("--recursive", action="store_true", help="Recursively scan input directory")
    parser.add_argument("--watch", action="store_true", help="Keep watching for new IQ files")
    parser.add_argument("--ignore-existing", action="store_true", help="In watch mode, process only new files")
    parser.add_argument("--watch-interval-sec", type=float, default=1.0, help="Watch polling interval")
    parser.add_argument("--ready-checks", type=int, default=3, help="Stable file-size checks")
    parser.add_argument("--ready-check-interval-sec", type=float, default=1.0, help="Delay between size checks")

    parser.add_argument("--dataset-root", default=DEFAULT_DATASET_ROOT, help="Dataset root containing normal/")
    parser.add_argument("--class-name", default="normal", help="Output class folder name")
    parser.add_argument("--demod-dir", default=DEFAULT_DEMOD_DIR, help="Directory for full demodulated WAV files")
    parser.add_argument("--metadata-csv", default=DEFAULT_METADATA_CSV, help="Clip metadata CSV path")
    parser.add_argument("--freq-table", default=DEFAULT_FREQ_TABLE, help="Detected frequency CSV path")
    parser.add_argument("--clear-metadata", action="store_true", help="Delete metadata CSV before running")
    parser.add_argument("--clear-freq-table", action="store_true", help="Delete frequency CSV before running")

    parser.add_argument("--input-format", default="cu8", choices=["cu8", "cs8", "cs16", "cf32"], help="IQ format")
    parser.add_argument("--skip-bytes", type=int, default=0, help="Bytes to skip before IQ samples")
    parser.add_argument("--center-freq", type=float, default=120_400_000, help="Fallback center frequency")
    parser.add_argument("--sample-rate", type=float, default=2_048_000, help="Fallback IQ sample rate")
    parser.add_argument("--parse-rf-from-filename", dest="parse_rf_from_filename", action="store_true", default=True, help="Parse fc..._fs... from filename")
    parser.add_argument("--no-parse-rf-from-filename", dest="parse_rf_from_filename", action="store_false", help="Always use fallback center/sample rate")
    parser.add_argument("--max-seconds", type=float, default=0.0, help="Read this many IQ seconds; 0 means full file")

    parser.add_argument("--judge-fft-size", type=int, default=4096)
    parser.add_argument("--judge-hop-size", type=int, default=2048)
    parser.add_argument("--dc-guard-bins", type=int, default=5)
    parser.add_argument("--edge-guard-bins", type=int, default=8)
    parser.add_argument("--peak-threshold-db", type=float, default=12.0)
    parser.add_argument("--strong-peak-threshold-db", type=float, default=20.0)
    parser.add_argument("--min-signal-frame-ratio", type=float, default=0.05)
    parser.add_argument("--min-occupied-bin-ratio", type=float, default=0.0008)
    parser.add_argument("--min-frequency-frame-ratio", type=float, default=0.02)
    parser.add_argument("--max-detected-freqs", type=int, default=8)
    parser.add_argument("--ignore-freq-tolerance-hz", type=float, default=50_000)

    parser.add_argument("--include-no-signal", action="store_true", help="Also demodulate fixed channels when judge says NO_SIGNAL")
    parser.add_argument("--fixed-channels", default="", help="Comma-separated absolute channel frequencies in Hz")
    parser.add_argument("--max-fixed-channels", type=int, default=3, help="Limit fixed channels when include-no-signal is used")
    parser.add_argument("--delete-no-signal-iq", action="store_true", help="Delete NO_SIGNAL IQ files that are not used for dataset clips")
    parser.add_argument("--move-no-signal-iq-dir", default="", help="Move unused NO_SIGNAL IQ files to this directory instead of keeping them")

    parser.add_argument("--audio-rate", type=float, default=16_000.0, help="Target audio rate")
    parser.add_argument("--demod-fft-size", type=int, default=1024, help="AM demod FFT size")
    parser.add_argument("--ampfactor", type=float, default=1.0, help="Extra audio gain")
    parser.add_argument("--clip-seconds", type=float, default=2.0, help="Clip window length")
    parser.add_argument("--step-seconds", type=float, default=1.0, help="Clip step length")
    parser.add_argument("--keep-last-short-clip", action="store_true", help="Pad and keep the final short clip")
    parser.add_argument("--min-last-seconds", type=float, default=1.0, help="Minimum tail length to pad")
    parser.add_argument("--normalize-clips", action="store_true", help="Peak-normalize each clip")
    return parser.parse_args()


def parse_freq_list(text: str) -> list[float]:
    freqs = []
    for part in text.split(","):
        part = part.strip()
        if part:
            freqs.append(float(part))
    return freqs


def safe_stem(text: str) -> str:
    text = re.sub(r"[^\w.-]+", "_", text, flags=re.UNICODE)
    return text.strip("._") or "item"


def normalize_audio(audio: np.ndarray) -> np.ndarray:
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak <= 1e-12:
        return audio
    return audio / peak


def clear_file_if_needed(path_text: str, enabled: bool) -> None:
    if not enabled:
        return
    path = Path(path_text)
    if path.exists():
        path.unlink()
        print(f"Cleared: {path}")


def handle_unused_no_signal_iq(path: Path, args: argparse.Namespace) -> None:
    if args.delete_no_signal_iq and args.move_no_signal_iq_dir:
        raise ValueError("Use either --delete-no-signal-iq or --move-no-signal-iq-dir, not both.")

    if args.delete_no_signal_iq:
        delete_targets = [path, *sidecar_metadata_paths(path)]
        for target in delete_targets:
            try:
                target.unlink()
                if target == path:
                    print(f"Deleted unused NO_SIGNAL IQ: {target}")
                else:
                    print(f"Deleted unused NO_SIGNAL metadata JSON: {target}")
            except FileNotFoundError:
                if target == path:
                    print(f"Unused NO_SIGNAL IQ already disappeared: {target}")
                else:
                    print(f"Unused NO_SIGNAL metadata JSON already disappeared: {target}")
        return

    if not args.move_no_signal_iq_dir:
        return

    target_dir = Path(args.move_no_signal_iq_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = unique_target_path(target_dir / path.name)
    sidecar_targets = [
        (sidecar, unique_target_path(target.with_suffix(sidecar.suffix)))
        for sidecar in sidecar_metadata_paths(path)
        if sidecar.exists()
    ]

    try:
        shutil.move(str(path), str(target))
        print(f"Moved unused NO_SIGNAL IQ to: {target}")
        for sidecar, sidecar_target in sidecar_targets:
            try:
                shutil.move(str(sidecar), str(sidecar_target))
                print(f"Moved unused NO_SIGNAL metadata to: {sidecar_target}")
            except FileNotFoundError:
                print(f"Unused NO_SIGNAL metadata already disappeared: {sidecar}")
    except FileNotFoundError:
        print(f"Unused NO_SIGNAL IQ already disappeared: {path}")


def append_metadata(rows: Sequence[ClipRow], csv_path_text: str) -> None:
    if not rows or not csv_path_text:
        return

    csv_path = Path(csv_path_text)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not csv_path.exists() or csv_path.stat().st_size == 0
    fieldnames = [
        "iq_file",
        "decision",
        "center_freq_hz",
        "sample_rate_hz",
        "channel_freq_hz",
        "source_wav",
        "clip_wav",
        "clip_index",
        "start_sec",
        "end_sec",
        "duration_sec",
        "audio_sample_rate",
        "label",
        "source_kind",
    ]

    with csv_path.open("a", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        if write_header:
            writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "iq_file": row.iq_file,
                    "decision": row.decision,
                    "center_freq_hz": f"{row.center_freq_hz:.0f}",
                    "sample_rate_hz": f"{row.sample_rate_hz:.0f}",
                    "channel_freq_hz": f"{row.channel_freq_hz:.0f}",
                    "source_wav": row.source_wav,
                    "clip_wav": row.clip_wav,
                    "clip_index": row.clip_index,
                    "start_sec": f"{row.start_sec:.3f}",
                    "end_sec": f"{row.end_sec:.3f}",
                    "duration_sec": f"{row.duration_sec:.3f}",
                    "audio_sample_rate": row.audio_sample_rate,
                    "label": row.label,
                    "source_kind": row.source_kind,
                }
            )


def choose_channels(args: argparse.Namespace, keep: bool, detected_freqs: Sequence[float], center_freq: float) -> list[float]:
    if keep:
        return dedupe_freqs(detected_freqs)

    if not args.include_no_signal:
        return []

    fixed = parse_freq_list(args.fixed_channels)
    if fixed:
        return dedupe_freqs(fixed)[: args.max_fixed_channels]

    return [center_freq]


def dedupe_freqs(freqs: Sequence[float]) -> list[float]:
    seen = set()
    out = []
    for freq in freqs:
        key = int(round(freq))
        if key in seen:
            continue
        seen.add(key)
        out.append(float(key))
    return out


def demodulate_channels(
    iq_path: Path,
    args: argparse.Namespace,
    center_freq: float,
    sample_rate: float,
    channel_freqs: Sequence[float],
) -> list[Path]:
    if not channel_freqs:
        return []

    validate_channels(center_freq, sample_rate, list(channel_freqs))
    iq = read_iq(
        path=str(iq_path),
        fmt=args.input_format,
        skip_bytes=args.skip_bytes,
        sample_rate=sample_rate,
        max_seconds=args.max_seconds,
    )
    audios, effective_audio_rate = demodulate_multi(
        iq=iq,
        sample_rate=sample_rate,
        center_freq=center_freq,
        channel_freqs=list(channel_freqs),
        audio_rate=args.audio_rate,
        fft_size=args.demod_fft_size,
        ampfactor=args.ampfactor,
    )

    output_dir = Path(args.demod_dir) / iq_path.stem
    output_paths = []
    for freq in channel_freqs:
        label = safe_freq_label(freq)
        output_path = output_dir / f"normal_{label}MHz.wav"
        write_wav(output_path, audios[freq], effective_audio_rate)
        output_paths.append(output_path)
        print(f"Wrote demod WAV: {output_path}")
    return output_paths


def slice_wav_to_normal(
    wav_path: Path,
    iq_path: Path,
    args: argparse.Namespace,
    decision: str,
    center_freq: float,
    sample_rate: float,
    channel_freq: float,
    source_kind: str,
) -> list[ClipRow]:
    audio, sr = sf.read(str(wav_path), always_2d=False)
    if audio.ndim == 2:
        audio = audio.mean(axis=1)
    audio = audio.astype(np.float32, copy=False)

    win_len = int(round(args.clip_seconds * sr))
    step_len = int(round(args.step_seconds * sr))
    if win_len <= 0:
        raise ValueError("--clip-seconds is too small")
    if step_len <= 0:
        raise ValueError("--step-seconds is too small")

    class_dir = Path(args.dataset_root) / args.class_name
    class_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    base_name = safe_stem(f"{iq_path.stem}_{wav_path.stem}")
    clip_index = 0
    start = 0
    total_samples = len(audio)

    while start + win_len <= total_samples:
        rows.append(
            write_clip(
                audio=audio[start:start + win_len],
                sr=sr,
                class_dir=class_dir,
                base_name=base_name,
                clip_index=clip_index,
                start=start,
                end=start + win_len,
                iq_path=iq_path,
                wav_path=wav_path,
                args=args,
                decision=decision,
                center_freq=center_freq,
                sample_rate=sample_rate,
                channel_freq=channel_freq,
                source_kind=source_kind,
                padded=False,
            )
        )
        clip_index += 1
        start += step_len

    if args.keep_last_short_clip and start < total_samples:
        remain = total_samples - start
        remain_seconds = remain / sr
        if remain_seconds >= args.min_last_seconds:
            clip = np.pad(audio[start:], (0, win_len - remain), mode="constant")
            rows.append(
                write_clip(
                    audio=clip,
                    sr=sr,
                    class_dir=class_dir,
                    base_name=base_name,
                    clip_index=clip_index,
                    start=start,
                    end=total_samples,
                    iq_path=iq_path,
                    wav_path=wav_path,
                    args=args,
                    decision=decision,
                    center_freq=center_freq,
                    sample_rate=sample_rate,
                    channel_freq=channel_freq,
                    source_kind=source_kind,
                    padded=True,
                )
            )

    return rows


def write_clip(
    audio: np.ndarray,
    sr: int,
    class_dir: Path,
    base_name: str,
    clip_index: int,
    start: int,
    end: int,
    iq_path: Path,
    wav_path: Path,
    args: argparse.Namespace,
    decision: str,
    center_freq: float,
    sample_rate: float,
    channel_freq: float,
    source_kind: str,
    padded: bool,
) -> ClipRow:
    clip = audio.astype(np.float32, copy=True)
    if args.normalize_clips:
        clip = normalize_audio(clip)

    start_sec = start / sr
    end_sec = end / sr
    suffix = "_pad" if padded else ""
    clip_name = f"{base_name}_clip{clip_index:04d}_{start_sec:.3f}s_{end_sec:.3f}s{suffix}.wav"
    clip_path = class_dir / clip_name
    sf.write(str(clip_path), clip, sr, subtype="PCM_16")

    return ClipRow(
        iq_file=str(iq_path),
        decision=decision,
        center_freq_hz=center_freq,
        sample_rate_hz=sample_rate,
        channel_freq_hz=channel_freq,
        source_wav=str(wav_path),
        clip_wav=str(clip_path),
        clip_index=clip_index,
        start_sec=start_sec,
        end_sec=end_sec,
        duration_sec=args.clip_seconds,
        audio_sample_rate=int(sr),
        label=args.class_name,
        source_kind=source_kind,
    )


def analyze_and_build(path: Path, args: argparse.Namespace) -> int:
    center_freq, sample_rate = resolve_rf_params(
        path=path,
        fallback_center_freq=args.center_freq,
        fallback_sample_rate=args.sample_rate,
        parse_filename=args.parse_rf_from_filename,
    )
    print("=" * 80)
    print(f"Processing IQ: {path}")
    print(f"RF params: center={center_freq:.0f} Hz, sample_rate={sample_rate:.0f} Hz")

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

    detected_freqs = [freq.freq_hz for freq in metrics.detected_freqs]
    channel_freqs = choose_channels(args, metrics.keep, detected_freqs, center_freq)
    if not channel_freqs:
        print("No channel selected; skipped.")
        if not metrics.keep:
            handle_unused_no_signal_iq(path, args)
        return 0

    decision = "KEEP" if metrics.keep else "NO_SIGNAL"
    source_kind = "detected_signal" if metrics.keep else "fixed_no_signal"
    wav_paths = demodulate_channels(path, args, center_freq, sample_rate, channel_freqs)

    total_clips = 0
    for wav_path, channel_freq in zip(wav_paths, channel_freqs):
        rows = slice_wav_to_normal(
            wav_path=wav_path,
            iq_path=path,
            args=args,
            decision=decision,
            center_freq=center_freq,
            sample_rate=sample_rate,
            channel_freq=channel_freq,
            source_kind=source_kind,
        )
        append_metadata(rows, args.metadata_csv)
        total_clips += len(rows)
        print(f"Sliced {len(rows)} normal clips from {wav_path.name}")

    print(f"Done: {total_clips} normal clip(s)")
    return total_clips


def iter_files(input_path: Path, args: argparse.Namespace) -> Iterable[Path]:
    yield from iter_iq_files(input_path, args.pattern, args.recursive)


def watch_loop(input_path: Path, args: argparse.Namespace) -> None:
    if not input_path.is_dir():
        raise ValueError("--watch requires --input to be a directory")

    seen = set()
    if args.ignore_existing:
        seen.update(path.resolve() for path in iter_files(input_path, args))
        print(f"Ignoring {len(seen)} existing IQ file(s).")

    print(f"Watching: {input_path}")
    while True:
        try:
            for path in list(iter_files(input_path, args)):
                key = path.resolve()
                if key in seen:
                    continue
                if not wait_file_ready(path, args.ready_checks, args.ready_check_interval_sec):
                    seen.add(key)
                    continue
                try:
                    analyze_and_build(path, args)
                except Exception as exc:
                    print(f"ERROR processing {path}: {exc}")
                seen.add(key)
            time.sleep(args.watch_interval_sec)
        except KeyboardInterrupt:
            print("Stopped.")
            return


def main() -> None:
    args = parse_args()
    if args.delete_no_signal_iq and args.move_no_signal_iq_dir:
        raise ValueError("Use either --delete-no-signal-iq or --move-no-signal-iq-dir, not both.")

    clear_file_if_needed(args.metadata_csv, args.clear_metadata)
    clear_file_if_needed(args.freq_table, args.clear_freq_table)

    input_path = Path(args.input)
    if args.watch:
        watch_loop(input_path, args)
        return

    files = list(iter_files(input_path, args))
    if not files:
        raise FileNotFoundError(f"No IQ files matched: {input_path}")

    total = 0
    print(f"Found {len(files)} IQ file(s).")
    for path in files:
        try:
            total += analyze_and_build(path, args)
        except Exception as exc:
            print(f"ERROR processing {path}: {exc}")
    print("=" * 80)
    print(f"All done. Total normal clips: {total}")
    print(f"Dataset class dir: {Path(args.dataset_root) / args.class_name}")
    print(f"Metadata CSV: {args.metadata_csv}")


if __name__ == "__main__":
    main()

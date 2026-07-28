# -*- coding: utf-8 -*-
"""
Build a sequential RTL-SDR capture plan from monitored target frequencies.

Edit only the target frequency config. This script keeps each band together,
then writes one capture profile per time window in band order.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any


DEFAULT_CONFIG = "target_freqs_auto_group.json"
DEFAULT_OUTPUT = "capture_plan_auto_group.json"


def parse_hz(value: str | int | float) -> int:
    if isinstance(value, (int, float)):
        num = float(value)
        if abs(num) < 1_000_000:
            return int(round(num * 1_000_000))
        return int(round(num))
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
            return int(round(float(text[: -len(suffix)]) * multiplier))
    return int(round(float(text)))


def format_mhz(freq_hz: int) -> str:
    return f"{freq_hz / 1_000_000:.3f}M"


def format_range_mhz(start_hz: int, end_hz: int) -> str:
    return f"{format_mhz(start_hz)}-{format_mhz(end_hz)}"


def choose_sample_rate_for_band(start_hz: int, end_hz: int, fallback: str = "2.048M") -> str:
    width_hz = max(0, int(end_hz) - int(start_hz))
    if width_hz <= 0:
        return fallback
    if width_hz <= 1_024_000:
        return "1.024M"
    return "2.048M"


def parse_text_targets(text: str) -> list[str]:
    targets = []
    for line in text.splitlines():
        clean = line.split("#", 1)[0].strip()
        if not clean:
            continue
        targets.extend(item.strip() for item in clean.split(",") if item.strip())
    return targets


def load_config(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        payload = json.loads(text)
        if isinstance(payload, dict):
            return payload
        if isinstance(payload, list):
            return {"target_freqs": payload}
        raise ValueError(f"JSON config must be an object or a list: {path}")

    targets = parse_text_targets(text)
    return {"target_freqs": targets}


def normalize_targets(config: dict[str, Any]) -> list[int]:
    raw_targets = config.get("target_freqs", [])
    if isinstance(raw_targets, str):
        raw_targets = [item.strip() for item in raw_targets.split(",") if item.strip()]
    if not isinstance(raw_targets, list) or not raw_targets:
        raise ValueError("target_freqs must contain at least one frequency")
    return sorted({parse_hz(item) for item in raw_targets})


def normalize_points(raw_points: Any) -> list[int]:
    if raw_points is None:
        return []
    if isinstance(raw_points, str):
        raw_points = [item.strip() for item in raw_points.split(",") if item.strip()]
    if not isinstance(raw_points, list):
        return []
    values = []
    for item in raw_points:
        if isinstance(item, dict):
            value = item.get("frequency", item.get("value", item.get("mhz")))
        else:
            value = item
        try:
            values.append(parse_hz(value))
        except Exception:
            continue
    return sorted(set(values))


def parse_band_entry(entry: dict[str, Any], index: int) -> dict[str, Any]:
    start_text = entry.get("start_freq", entry.get("start", ""))
    end_text = entry.get("end_freq", entry.get("end", ""))
    band_range = str(entry.get("range", "")).replace("MHz", "").replace("MHz", "").replace(" ", "")
    if (not start_text or not end_text) and "-" in band_range:
        try:
            start_text, end_text = band_range.split("-", 1)
        except ValueError:
            start_text, end_text = "", ""

    if not start_text or not end_text:
        raise ValueError(f"band #{index} must define start/end frequency")

    start_hz = parse_hz(start_text)
    end_hz = parse_hz(end_text)
    if end_hz <= start_hz:
        raise ValueError(f"band #{index} end_freq must be greater than start_freq")

    mode = str(entry.get("mode", "manual")).strip().lower() or "manual"
    if mode not in {"manual", "auto"}:
        mode = "manual"

    sample_time = float(entry.get("sample_time", entry.get("window_time", entry.get("duration", 1.0))))
    total_time = float(entry.get("total_time", entry.get("scan_time", entry.get("period", sample_time))))
    interval = float(entry.get("interval", 0))

    points = normalize_points(
        entry.get("monitor_points", entry.get("points", entry.get("target_freqs", [])))
    )

    return {
        "name": str(entry.get("name", f"band_{index}")).strip() or f"band_{index}",
        "start_freq_hz": start_hz,
        "end_freq_hz": end_hz,
        "mode": mode,
        "monitor_points_hz": points,
        "total_time_sec": max(0.0, total_time),
        "sample_time_sec": max(0.0, sample_time),
        "interval_sec": max(0.0, interval),
        "status": str(entry.get("status", "")).strip(),
        "gain": entry.get("gain"),
        "tuner_bandwidth": entry.get("tuner_bandwidth"),
        "sample_rate": entry.get("sample_rate"),
    }


def normalize_bands(config: dict[str, Any]) -> list[dict[str, Any]]:
    bands = config.get("bands")
    if isinstance(bands, list) and bands:
        return [parse_band_entry(entry, index + 1) for index, entry in enumerate(bands) if isinstance(entry, dict)]

    partitions = config.get("partitions")
    if isinstance(partitions, list) and partitions:
        normalized = []
        for index, entry in enumerate(partitions, start=1):
            if not isinstance(entry, dict):
                continue
            band = parse_band_entry(
                {
                    "name": entry.get("name", f"band_{index}"),
                    "range": entry.get("range", ""),
                    "mode": entry.get("mode", "manual"),
                    "monitor_points": entry.get("points", []),
                    "total_time": entry.get("total_time", config.get("duration", 5)),
                    "sample_time": entry.get("sample_time", 1),
                    "interval": entry.get("interval", config.get("interval", 0)),
                    "gain": entry.get("gain", config.get("gain", "30")),
                    "tuner_bandwidth": entry.get("tuner_bandwidth", config.get("tuner_bandwidth", "0")),
                    "sample_rate": entry.get("sample_rate"),
                    "status": entry.get("status", ""),
                },
                index,
            )
            normalized.append(band)
        if normalized:
            return normalized

    return []


def group_targets(targets: list[int], group_start: int, group_width: int) -> dict[int, list[int]]:
    grouped: dict[int, list[int]] = {}
    for freq in targets:
        index = math.floor((freq - group_start) / group_width)
        low = group_start + index * group_width
        grouped.setdefault(low, []).append(freq)
    return dict(sorted(grouped.items()))


def build_profiles(config: dict[str, Any]) -> list[dict[str, Any]]:
    sample_rate = config.get("sample_rate", "2.048M")
    gain = config.get("gain", "30")
    tuner_bandwidth = config.get("tuner_bandwidth", "0")

    bands = normalize_bands(config)
    if bands:
        active_bands = [
            band for band in bands
            if band["mode"] == "auto" or band["monitor_points_hz"]
        ]
        if not active_bands:
            return []

        profiles: list[dict[str, Any]] = []
        for band in active_bands:
            window_count = max(
                1,
                int(
                    math.ceil(
                        max(0.0, float(band["total_time_sec"]))
                        / max(0.001, float(band["sample_time_sec"]))
                    )
                ),
            )
            for cycle in range(window_count):
                duration = band["sample_time_sec"] if band["sample_time_sec"] > 0 else 1.0
                remaining = max(0.0, band["total_time_sec"] - cycle * duration)
                if remaining > 0:
                    duration = min(duration, remaining)
                center = int(round((band["start_freq_hz"] + band["end_freq_hz"]) / 2.0))
                label = format_range_mhz(band["start_freq_hz"], band["end_freq_hz"])
                monitor_points = band["monitor_points_hz"]
                band_sample_rate = band.get("sample_rate") or choose_sample_rate_for_band(
                    band["start_freq_hz"],
                    band["end_freq_hz"],
                    str(sample_rate),
                )
                profiles.append(
                    {
                        "name": f"{band['name']}_w{cycle + 1}",
                        "band_name": band["name"],
                        "band_mode": band["mode"],
                        "band_start_freq": format_mhz(band["start_freq_hz"]),
                        "band_end_freq": format_mhz(band["end_freq_hz"]),
                        "band_window_index": cycle + 1,
                        "band_window_count": window_count,
                        "band_total_time": band["total_time_sec"],
                        "band_sample_time": band["sample_time_sec"],
                        "monitor_points": ", ".join(format_mhz(freq) for freq in monitor_points),
                        "target_freqs": ", ".join(
                            format_mhz(freq) for freq in monitor_points if band["mode"] == "manual"
                        ),
                        "center_freq": format_mhz(center),
                        "sample_rate": band_sample_rate,
                        "duration": round(duration, 3),
                        "interval": band["interval_sec"],
                        "gain": band.get("gain") or gain,
                        "tuner_bandwidth": band.get("tuner_bandwidth") or tuner_bandwidth,
                        "profile_label": label,
                    }
                )
        return profiles

    targets = normalize_targets(config)
    group_start = parse_hz(config.get("group_start", "118M"))
    group_width = parse_hz(config.get("group_width", "2M"))
    if group_width <= 0:
        raise ValueError("group_width must be positive")

    duration = config.get("duration", 5)
    interval = config.get("interval", 1)

    profiles = []
    for low, freqs in group_targets(targets, group_start, group_width).items():
        high = low + group_width
        center = low + group_width // 2
        label = f"{format_mhz(low)}-{format_mhz(high)}"
        profiles.append(
            {
                "name": f"group_{label}",
                "target_freqs": ", ".join(format_mhz(freq) for freq in freqs),
                "center_freq": format_mhz(center),
                "sample_rate": sample_rate,
                "duration": duration,
                "interval": interval,
                "gain": gain,
                "tuner_bandwidth": tuner_bandwidth,
            }
        )
    return profiles


def write_plan(profiles: list[dict[str, Any]], output_path: Path) -> None:
    output_path.write_text(
        json.dumps({"profiles": profiles}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build RTL-SDR capture plan from target frequencies")
    parser.add_argument("--config", default=DEFAULT_CONFIG, help="Target frequency config file, txt or JSON")
    parser.add_argument("--output", default=DEFAULT_OUTPUT, help="Generated capture plan JSON")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config_path = Path(args.config)
    output_path = Path(args.output)
    config = load_config(config_path)
    profiles = build_profiles(config)
    write_plan(profiles, output_path)

    print(f"Generated capture plan: {output_path}")
    for profile in profiles:
        print(
            f"{profile['name']} | targets={profile['target_freqs']} | "
            f"center={profile['center_freq']} | sample_rate={profile['sample_rate']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# -*- coding: utf-8 -*-
"""
Build a round-robin RTL-SDR capture plan from monitored target frequencies.

Edit only the target frequency config. This script groups targets into fixed
RF windows, then writes one capture profile per occupied window.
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


def group_targets(targets: list[int], group_start: int, group_width: int) -> dict[int, list[int]]:
    grouped: dict[int, list[int]] = {}
    for freq in targets:
        index = math.floor((freq - group_start) / group_width)
        low = group_start + index * group_width
        grouped.setdefault(low, []).append(freq)
    return dict(sorted(grouped.items()))


def build_profiles(config: dict[str, Any]) -> list[dict[str, Any]]:
    targets = normalize_targets(config)
    group_start = parse_hz(config.get("group_start", "118M"))
    group_width = parse_hz(config.get("group_width", "2M"))
    if group_width <= 0:
        raise ValueError("group_width must be positive")

    sample_rate = config.get("sample_rate", "2.048M")
    duration = config.get("duration", 5)
    interval = config.get("interval", 1)
    gain = config.get("gain", "30")
    tuner_bandwidth = config.get("tuner_bandwidth", "0")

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

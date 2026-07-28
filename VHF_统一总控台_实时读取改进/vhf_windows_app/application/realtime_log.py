from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class RealtimeLogEntry:
    timestamp: str
    band: str
    frequency: str
    state: str


def _format_frequency(item: dict[str, Any]) -> str:
    value = item.get("frequency_mhz")
    try:
        return f"{float(value):.3f} MHz"
    except (TypeError, ValueError):
        hz = item.get("frequency_hz")
        try:
            return f"{float(hz) / 1_000_000.0:.3f} MHz"
        except (TypeError, ValueError):
            return "未知频点"


def _format_timestamp(value: Any) -> str:
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if "T" in text:
            text = text.replace("T", " ")
        if text.endswith("+00:00"):
            text = text[:-6]
        return text
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _latest_window(item: dict[str, Any]) -> dict[str, Any]:
    windows = item.get("windows", [])
    if isinstance(windows, list) and windows:
        latest = windows[-1]
        if isinstance(latest, dict):
            return latest
    return {}


def build_realtime_log_entries(
    status: dict[str, Any],
    seen_signatures: set[str],
) -> list[RealtimeLogEntry]:
    monitor = status.get("monitor", {})
    if not isinstance(monitor, dict):
        return []

    frequencies = monitor.get("frequencies", {})
    if not isinstance(frequencies, dict):
        return []

    entries: list[RealtimeLogEntry] = []
    fallback_band = str(monitor.get("current_band", "") or "")

    for raw_key, raw_item in sorted(frequencies.items()):
        if not isinstance(raw_item, dict):
            continue

        latest = _latest_window(raw_item)
        frequency = _format_frequency(raw_item)
        band = str(raw_item.get("current_band") or fallback_band or "未知频段")
        state = str(raw_item.get("decision") or latest.get("decision") or "")
        timestamp = _format_timestamp(latest.get("time") or status.get("server_time"))

        signature = "|".join(
            [
                str(raw_key),
                str(raw_item.get("round_id", "")),
                str(raw_item.get("current_window_index", "")),
                str(len(raw_item.get("windows", [])) if isinstance(raw_item.get("windows"), list) else 0),
                str(latest.get("time", "")),
                state,
            ]
        )
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)

        entries.append(
            RealtimeLogEntry(
                timestamp=timestamp,
                band=band,
                frequency=frequency,
                state=state,
            )
        )

    return entries

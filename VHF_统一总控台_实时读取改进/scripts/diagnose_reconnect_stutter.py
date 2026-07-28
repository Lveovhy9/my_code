# -*- coding: utf-8 -*-
"""Diagnose SSE reconnects and realtime push stalls.

Reads the Windows-side realtime push log and, optionally, the Orange Pi
api_timing.log over SSH. It prints a compact summary focused on:

* reconnect/restart evidence
* long push gaps
* whether long gaps correlate with alarm artifact work or slow server status
"""

from __future__ import annotations

import argparse
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


try:
    import paramiko  # type: ignore
except Exception:  # pragma: no cover
    paramiko = None


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PUSH_LOG = ROOT / "logs" / "realtime_push.log"

PUSH_RE = re.compile(
    r"^\[(?P<time>\d\d:\d\d:\d\d\.\d{3})\]\s+recv#(?P<recv>\d+)\s+remote=(?P<remote>\S+)\s+"
    r"gap_ms=(?P<gap>-|\d+)\s+state=(?P<state>[A-Z_]+)\s+capture=(?P<capture>\d+)\s+"
    r"processed_iq=(?P<processed>\d+)\s+pending_iq=(?P<pending>\d+)\s+"
    r"iq_files=(?P<iq>\d+)\s+part_files=(?P<part>\d+)\s+queue=(?P<queue>-|\d+)"
)
SSE_DOWN_RE = re.compile(r"SSE_DISCONNECTED|实时推送断开|自动重连|connection.*error|timeout", re.I)
API_EVENTS_RE = re.compile(
    r"\[(?P<date>\d{4}-\d\d-\d\d)\s+(?P<time>\d\d:\d\d:\d\d)\]\s+api=events\s+cycle=(?P<cycle>\d+)\s+"
    r"status_ms=(?P<status>\d+)\s+encode_ms=(?P<encode>\d+)\s+send_ms=(?P<send>\d+)\s+total_ms=(?P<total>\d+)\s+"
    r"interval_sec=(?P<interval>[\d.]+)\s+logs=(?P<logs>\d+)\s+monitor=(?P<monitor>\d+)\s+lite=(?P<lite>\d+)\s+"
    r"state=(?P<state>[A-Z_]+)\s+running=(?P<running>[A-Za-z0-9_,]+)\s+capture=(?P<capture>\d+)\s+"
    r"pipeline=(?P<pipeline>\d+)\s+iq=(?P<iq>\d+)\s+part=(?P<part>\d+)\s+alarm=(?P<alarm>\d+)\s+"
    r"cross=(?P<cross>\d+)\s+unknown=(?P<unknown>\d+)"
)
API_STATUS_RE = re.compile(
    r"\[(?P<date>\d{4}-\d\d-\d\d)\s+(?P<time>\d\d:\d\d:\d\d)\]\s+api=status\s+"
    r"status_ms=(?P<status>\d+).*?capture=(?P<capture>\d+)\s+pipeline=(?P<pipeline>\d+)\s+"
    r"iq=(?P<iq>\d+)\s+part=(?P<part>\d+)\s+alarm=(?P<alarm>\d+)\s+cross=(?P<cross>\d+)"
)
ARTIFACT_RE = re.compile(r"报警 IQ|IQ 已回传|时频数据已就绪|artifact", re.I)


def tail_lines(path: Path, max_lines: int) -> list[str]:
    if not path.exists():
        return []
    try:
        size = path.stat().st_size
        with path.open("rb") as file:
            file.seek(max(0, size - 1024 * 1024))
            text = file.read().decode("utf-8", errors="replace")
        return text.splitlines()[-max_lines:]
    except OSError:
        return []


def parse_int(value: str) -> int:
    try:
        return int(value)
    except Exception:
        return 0


def collect_push_stats(lines: list[str], gap_threshold_ms: int) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    reconnect_markers: list[str] = []
    recv1_lines: list[str] = []
    states: Counter[str] = Counter()
    artifact_rows: list[str] = []

    last_recv = None
    for line in lines:
        m = PUSH_RE.search(line)
        if m:
            row = m.groupdict()
            row["recv"] = parse_int(row["recv"])
            row["gap"] = None if row["gap"] == "-" else parse_int(row["gap"])
            row["capture"] = parse_int(row["capture"])
            row["processed"] = parse_int(row["processed"])
            row["pending"] = parse_int(row["pending"])
            row["iq"] = parse_int(row["iq"])
            row["part"] = parse_int(row["part"])
            row["queue"] = None if row["queue"] == "-" else parse_int(row["queue"])
            rows.append(row)
            states[row["state"]] += 1
            if row["recv"] == 1:
                recv1_lines.append(line)
                if last_recv is not None:
                    reconnect_markers.append(line)
            last_recv = row["recv"]
            continue
        if SSE_DOWN_RE.search(line):
            reconnect_markers.append(line)
        if ARTIFACT_RE.search(line):
            artifact_rows.append(line)

    big_gaps = [r for r in rows if isinstance(r.get("gap"), int) and r["gap"] >= gap_threshold_ms]
    gap_zero_rows = [r for r in rows if r.get("capture") == 0 and r.get("processed") == 0]
    queue_max = max((int(r.get("queue") or 0) for r in rows), default=0)
    gap_max = max((int(r.get("gap") or 0) for r in rows if isinstance(r.get("gap"), int)), default=0)
    return {
        "rows": rows,
        "big_gaps": big_gaps,
        "gap_zero_rows": gap_zero_rows,
        "queue_max": queue_max,
        "gap_max": gap_max,
        "states": states,
        "recv1_lines": recv1_lines,
        "reconnect_markers": reconnect_markers,
        "artifact_rows": artifact_rows,
    }


def collect_api_stats(lines: list[str]) -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    statuses: list[dict[str, Any]] = []
    cycle_reset_lines: list[str] = []
    last_cycle = None
    cycle_counts_by_time: Counter[str] = Counter()
    status_slow: list[dict[str, Any]] = []
    artifact_rows: list[str] = []

    for line in lines:
        m = API_EVENTS_RE.search(line)
        if m:
            row = m.groupdict()
            row["cycle"] = parse_int(row["cycle"])
            row["status"] = parse_int(row["status"])
            row["total"] = parse_int(row["total"])
            row["capture"] = parse_int(row["capture"])
            row["pipeline"] = parse_int(row["pipeline"])
            row["iq"] = parse_int(row["iq"])
            row["part"] = parse_int(row["part"])
            row["alarm"] = parse_int(row["alarm"])
            row["cross"] = parse_int(row["cross"])
            row["unknown"] = parse_int(row["unknown"])
            events.append(row)
            ts = f"{row['date']} {row['time']}"
            cycle_counts_by_time[ts] += 1
            if last_cycle is not None and row["cycle"] == 1 and last_cycle > 1:
                cycle_reset_lines.append(line)
            last_cycle = row["cycle"]
            if row["status"] >= 200 or row["total"] >= 250:
                status_slow.append(row)
            continue
        m = API_STATUS_RE.search(line)
        if m:
            row = m.groupdict()
            row["status"] = parse_int(row["status"])
            statuses.append(row)
            if row["status"] >= 200:
                status_slow.append(row)
        if ARTIFACT_RE.search(line):
            artifact_rows.append(line)

    multi_event_seconds = [(ts, count) for ts, count in cycle_counts_by_time.items() if count >= 2]
    return {
        "events": events,
        "statuses": statuses,
        "cycle_reset_lines": cycle_reset_lines,
        "multi_event_seconds": sorted(multi_event_seconds, key=lambda item: item[1], reverse=True),
        "status_slow": status_slow,
        "artifact_rows": artifact_rows,
    }


def fetch_remote_log(host: str, user: str, password: str, remote_path: str, tail: int) -> list[str]:
    if paramiko is None:
        raise RuntimeError("paramiko is not installed")
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(host, username=user, password=password, timeout=15, banner_timeout=20, auth_timeout=20, look_for_keys=False, allow_agent=False)
    try:
        cmd = f"tail -n {int(tail)} {remote_path} 2>/dev/null || true"
        stdin, stdout, stderr = ssh.exec_command(cmd, timeout=30)
        text = stdout.read().decode("utf-8", errors="replace")
        _ = stderr.read()
        return text.splitlines()
    finally:
        ssh.close()


def print_section(title: str) -> None:
    print()
    print(f"== {title} ==")


def main() -> int:
    parser = argparse.ArgumentParser(description="Diagnose reconnects and realtime stalls")
    parser.add_argument("--push-log", type=Path, default=DEFAULT_PUSH_LOG)
    parser.add_argument("--push-lines", type=int, default=300)
    parser.add_argument("--gap-ms", type=int, default=2000)
    parser.add_argument("--api-log", type=Path, default=None)
    parser.add_argument("--remote-host", default="")
    parser.add_argument("--remote-user", default="orangepi")
    parser.add_argument("--remote-password", default="")
    parser.add_argument("--remote-path", default="/home/orangepi/vhf_realtime_control_center_20260707/logs/api_timing.log")
    parser.add_argument("--remote-tail", type=int, default=300)
    args = parser.parse_args()

    push_lines = tail_lines(args.push_log, args.push_lines)
    push = collect_push_stats(push_lines, args.gap_ms)

    api_lines: list[str] = []
    if args.api_log is not None:
        api_lines = tail_lines(args.api_log, args.push_lines)
    elif args.remote_host and args.remote_password:
        api_lines = fetch_remote_log(args.remote_host, args.remote_user, args.remote_password, args.remote_path, args.remote_tail)

    print_section("Main push log")
    print(f"log: {args.push_log}")
    print(f"lines: {len(push_lines)}")
    print(f"recv rows: {len(push['rows'])}")
    print(f"big gaps >= {args.gap_ms} ms: {len(push['big_gaps'])}")
    print(f"max gap: {push['gap_max']} ms")
    print(f"queue max: {push['queue_max']}")
    if push["states"]:
        print("states:", ", ".join(f"{k}={v}" for k, v in push["states"].most_common()))
    if push["recv1_lines"]:
        print(f"recv#1 markers: {len(push['recv1_lines'])}")
        for line in push["recv1_lines"][-5:]:
            print(f"  {line[:200]}")
    if push["reconnect_markers"]:
        print(f"reconnect markers: {len(push['reconnect_markers'])}")
        for line in push["reconnect_markers"][-5:]:
            print(f"  {line[:200]}")
    if push["big_gaps"]:
        print("top gaps:")
        for row in sorted(push["big_gaps"], key=lambda item: int(item.get("gap") or 0), reverse=True)[:8]:
            print(
                f"  {row['gap']} ms | recv#{row['recv']} state={row['state']} "
                f"capture={row['capture']} processed={row['processed']} pending={row['pending']} queue={row['queue']}"
            )
    if push["artifact_rows"]:
        print("recent artifact lines:")
        for line in push["artifact_rows"][-8:]:
            print(f"  {line[:220]}")

    if api_lines:
        api = collect_api_stats(api_lines)
        print_section("Orange Pi api_timing")
        print(f"log source: {'remote SSH' if args.remote_host and args.remote_password else args.api_log}")
        print(f"lines: {len(api_lines)}")
        print(f"event rows: {len(api['events'])}")
        print(f"status rows: {len(api['statuses'])}")
        print(f"cycle resets to 1: {len(api['cycle_reset_lines'])}")
        print(f"slow status/event rows: {len(api['status_slow'])}")
        if api["multi_event_seconds"]:
            print("seconds with >=2 event cycles:")
            for ts, count in api["multi_event_seconds"][-8:]:
                print(f"  {ts}: {count}")
        if api["cycle_reset_lines"]:
            print("cycle reset samples:")
            for line in api["cycle_reset_lines"][-5:]:
                print(f"  {line[:220]}")
        if api["status_slow"]:
            print("slow api samples:")
            for row in api["status_slow"][-8:]:
                if "cycle" in row:
                    print(
                        f"  {row['date']} {row['time']} cycle={row['cycle']} total={row['total']}ms "
                        f"status={row['status']}ms capture={row['capture']} pipeline={row['pipeline']} iq={row['iq']} part={row['part']}"
                    )
                else:
                    print(f"  {row['date']} {row['time']} status={row['status']}ms capture={row['capture']} pipeline={row['pipeline']} iq={row['iq']}")
        if api["artifact_rows"]:
            print("recent api artifact lines:")
            for line in api["artifact_rows"][-8:]:
                print(f"  {line[:220]}")

    print_section("Short conclusion")
    if push["recv1_lines"] or push["reconnect_markers"]:
        print("1. There is reconnect evidence in the push log. Check whether the GUI was restarted or the SSE reader was forced to reopen.")
    else:
        print("1. No clear reconnect marker in the sampled push log.")
    if push["big_gaps"]:
        print("2. The long stalls are real. If they align with artifact lines, the alarm IQ/artifact path is the likely blocker.")
    else:
        print("2. No long stalls in the sampled push log.")
    if api_lines and any(row.get("status", 0) >= 200 for row in api.get("status_slow", [])):
        print("3. The Orange Pi occasionally spends >200ms building status. That is noticeable but not usually enough alone to cause multi-second freezes.")
    if api_lines and api["cycle_reset_lines"]:
        print("4. The remote SSE cycle reset suggests the event stream was reopened at least once.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

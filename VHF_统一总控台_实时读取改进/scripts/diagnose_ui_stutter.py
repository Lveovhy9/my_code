# -*- coding: utf-8 -*-
"""Diagnose Windows GUI realtime stutter from local logs.

This script does not modify runtime state. It only reads local log files and
prints high-signal timing clues.
"""

from __future__ import annotations

import argparse
import re
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
MAIN_LOG = ROOT / "logs" / "realtime_push.log"
FREQ_LOG = ROOT.parent / "VHF框架" / "logs" / "frequency_realtime.log"


TIME_RE = re.compile(r"\[(\d\d:\d\d:\d\d\.\d{3})\]")
PLAIN_TIME_RE = re.compile(r"^(\d\d:\d\d:\d\d)")
GAP_RE = re.compile(r"gap_ms=(\d+)")
QUEUE_RE = re.compile(r"queue=(\d+)")
RECV_RE = re.compile(r"recv#(\d+)")
RENDER_RE = re.compile(r"render_ms=(\d+)")


def tail_lines(path: Path, max_lines: int) -> list[str]:
    if not path.exists():
        return []
    try:
        with path.open("rb") as file:
            size = path.stat().st_size
            file.seek(max(0, size - 1024 * 1024))
            text = file.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    return text.splitlines()[-max_lines:]


def line_time(line: str) -> str:
    match = TIME_RE.search(line)
    if match:
        return match.group(1)
    match = PLAIN_TIME_RE.search(line)
    return match.group(1) if match else ""


def diagnose_main_log(lines: list[str], gap_threshold_ms: int) -> None:
    print("== 主控实时推送日志 ==")
    if not lines:
        print("未找到 realtime_push.log")
        return

    recv_rows: list[tuple[int, str]] = []
    render_values: list[int] = []
    queue_values: list[int] = []
    alarm_work_rows: list[str] = []
    state_counter: Counter[str] = Counter()

    for line in lines:
        gap_match = GAP_RE.search(line)
        if gap_match:
            gap = int(gap_match.group(1))
            recv_rows.append((gap, line))
        render_match = RENDER_RE.search(line)
        if render_match:
            render_values.append(int(render_match.group(1)))
        queue_match = QUEUE_RE.search(line)
        if queue_match:
            queue_values.append(int(queue_match.group(1)))
        if "IQ" in line or "artifact" in line or "spectrogram" in line:
            alarm_work_rows.append(line)
        state_match = re.search(r"state=([A-Z_]+)", line)
        if state_match:
            state_counter[state_match.group(1)] += 1

    recent_recv = recv_rows[-80:]
    big_gaps = [(gap, line) for gap, line in recent_recv if gap >= gap_threshold_ms]
    print(f"读取行数: {len(lines)}")
    print(f"最近 recv 数: {len(recent_recv)}")
    print(f"最近超过 {gap_threshold_ms} ms 的推送断点: {len(big_gaps)}")
    if recent_recv:
        gaps = [gap for gap, _line in recent_recv]
        print(f"最近 gap: min={min(gaps)} ms, max={max(gaps)} ms, avg={sum(gaps)//len(gaps)} ms")
    if render_values:
        print(f"render_ms: max={max(render_values)} ms, avg={sum(render_values)//len(render_values)} ms")
    if queue_values:
        print(f"queue: max={max(queue_values)}, last={queue_values[-1]}")
    if state_counter:
        print("状态分布:", ", ".join(f"{key}={value}" for key, value in state_counter.most_common()))

    print("\n最近最大断点:")
    for gap, line in sorted(recent_recv, key=lambda item: item[0], reverse=True)[:8]:
        print(f"- {gap} ms | {line[:220]}")

    if alarm_work_rows:
        print("\n最近报警/时频图相关操作:")
        for line in alarm_work_rows[-12:]:
            print(f"- {line[:220]}")


def diagnose_frequency_log(lines: list[str]) -> None:
    print("\n== 频点配置实时窗口日志 ==")
    if not lines:
        print("未找到 frequency_realtime.log")
        return
    buckets: Counter[str] = Counter()
    for line in lines:
        t = line_time(line)
        if t:
            buckets[t] += 1
    bursts = [(t, count) for t, count in buckets.items() if count >= 3]
    print(f"读取行数: {len(lines)}")
    print(f"同一秒内堆积 3 条以上的时间点: {len(bursts)}")
    for t, count in bursts[-12:]:
        print(f"- {t}: {count} 条")
    print("\n最近频点窗口记录:")
    for line in lines[-15:]:
        print(f"- {line[:220]}")


def print_conclusion() -> None:
    print("\n== 初步判断 ==")
    print("1. 如果 render_ms 很低但 gap_ms 很高，说明主要不是控件绘制慢，而是事件处理/后台任务阻塞。")
    print("2. 如果断点附近出现 IQ 回传或时频图生成，优先怀疑报警详情处理抢占了实时推送。")
    print("3. 如果 frequency_realtime.log 同一秒堆积多条，说明前端收到/处理推送出现批量补偿，所以 W1-W5 会跳格。")
    print("4. 下一步建议把报警 IQ 下载/时频图生成改成严格的后台队列，并且默认只在点击详情时生成。")


def main() -> None:
    parser = argparse.ArgumentParser(description="Diagnose VHF GUI realtime stutter from local logs")
    parser.add_argument("--lines", type=int, default=300, help="Tail lines to inspect from each log")
    parser.add_argument("--gap-ms", type=int, default=2000, help="Gap threshold in milliseconds")
    args = parser.parse_args()

    diagnose_main_log(tail_lines(MAIN_LOG, args.lines), args.gap_ms)
    diagnose_frequency_log(tail_lines(FREQ_LOG, args.lines))
    print_conclusion()


if __name__ == "__main__":
    main()

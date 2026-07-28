# -*- coding: utf-8 -*-
"""Small HTTP control API for the Orange Pi realtime VHF monitor."""

from __future__ import annotations

import argparse
import csv
import json
import os
import math
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse
from uuid import uuid4


PROJECT_DIR = Path(__file__).resolve().parent.parent
SCRIPT_DIR = PROJECT_DIR / "scripts"
ENV_PATH = SCRIPT_DIR / "realtime_monitor.env"
TARGET_CONFIG_PATH = PROJECT_DIR / "rtl_iq_capture_windows" / "target_freqs_auto_group.json"
OPERATION_LOCK = threading.Lock()
RUN_STATE_LOCK = threading.Lock()
OPERATION: dict[str, Any] = {
    "running": False,
    "kind": "",
    "started_at": 0.0,
    "finished_at": 0.0,
    "result": None,
    "error": "",
}
CSV_ROW_CACHE: dict[str, dict[str, Any]] = {}
CAPTURE_OK_ROW_CACHE: dict[str, dict[str, Any]] = {}
FILE_COUNT_CACHE: dict[str, dict[str, Any]] = {}
FILE_COUNT_CACHE_TTL_SEC = 3.0
MONITOR_CACHE: dict[str, Any] = {
    "key": None,
    "time": 0.0,
    "value": {"frequencies": {}},
}
MONITOR_CACHE_TTL_SEC = 0.9
STATUS_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
STATUS_BUILD_LOCK = threading.Lock()
API_TIMING_LOG_PATH = PROJECT_DIR / "logs" / "api_timing.log"
API_TIMING_LOG_LOCK = threading.Lock()

ALLOWED_ENV_KEYS = {
    "CENTER_FREQ",
    "SAMPLE_RATE",
    "GAIN",
    "PPM",
    "DEVICE_INDEX",
    "SEGMENT_SECONDS",
    "CAPTURE_REPEAT",
    "CAPTURE_INTERVAL_SEC",
    "USE_CAPTURE_PLAN",
    "FIXED_CHANNELS",
    "FIXED_ENERGY_CHECK",
    "ENABLE_UNKNOWN_SCAN",
    "UNKNOWN_SCAN_EVERY_N_FILES",
    "UNKNOWN_IGNORE_KNOWN_HZ",
    "UNKNOWN_MIN_MARGIN_DB",
    "UNKNOWN_MAX_FREQS",
    "MAX_SECONDS",
    "ENABLE_YAMNET",
    "DEMOD_WORKERS",
    "WARMUP_YAMNET_ON_START",
    "WARMUP_PIPELINE_ON_START",
    "WARMUP_ALARM_ANALYSIS_ON_START",
    "WARMUP_SECONDS",
    "PIPELINE_READY_TIMEOUT_SEC",
    "ALARM_WINDOW_TABLE",
    "ALARM_ARTIFACT_DIR",
    "ENABLE_CROSS_IQ_ALARM",
    "CROSS_IQ_WINDOW_FILES",
    "CROSS_IQ_BAD_RATIO",
    "DELETE_NO_SIGNAL",
    "ENABLE_LOCAL_CLOUD",
    "LOCAL_CLOUD_HOST",
    "LOCAL_CLOUD_PORT",
}


def read_text(path: Path, default: str = "") -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return default


def read_env(path: Path = ENV_PATH) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in read_text(path).splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def write_env(updates: dict[str, Any], path: Path = ENV_PATH) -> None:
    existing = read_text(path).splitlines()
    clean_updates = {
        str(key): str(value)
        for key, value in updates.items()
        if str(key) in ALLOWED_ENV_KEYS
    }
    seen: set[str] = set()
    output: list[str] = []
    for raw in existing:
        stripped = raw.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in clean_updates:
                output.append(f"{key}={clean_updates[key]}")
                seen.add(key)
                continue
        output.append(raw)
    for key in sorted(clean_updates):
        if key not in seen:
            output.append(f"{key}={clean_updates[key]}")
    path.write_text("\n".join(output).rstrip() + "\n", encoding="utf-8")


def run_state_path() -> Path:
    env = read_env()
    return PROJECT_DIR / env.get("RUN_DIR", "run") / "control_run_state.json"


def generate_run_id() -> str:
    timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    suffix = uuid4().hex[:4]
    return f"run_{timestamp}_{suffix}"


def invalidate_status_cache() -> None:
    with STATUS_BUILD_LOCK:
        STATUS_CACHE.clear()


def get_current_run_id() -> str | None:
    with RUN_STATE_LOCK:
        path = run_state_path()
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        run_id = payload.get("run_id") if isinstance(payload, dict) else None
        return run_id if isinstance(run_id, str) and run_id else None


def set_current_run_id(run_id: str) -> None:
    with RUN_STATE_LOCK:
        path = run_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "created_at": time.time(),
                },
                ensure_ascii=False,
                indent=2,
            ) + "\n",
            encoding="utf-8",
        )
    invalidate_status_cache()


def build_child_env(run_id: str | None) -> dict[str, str]:
    env = os.environ.copy()
    if run_id:
        env["VHF_RUN_ID"] = run_id
    else:
        env.pop("VHF_RUN_ID", None)
    return env


def append_api_timing_log(line: str) -> None:
    try:
        API_TIMING_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with API_TIMING_LOG_LOCK:
            with API_TIMING_LOG_PATH.open("a", encoding="utf-8") as file:
                file.write(line.rstrip("\n") + "\n")
    except OSError:
        pass


def brief_status_text(status: dict[str, Any]) -> str:
    counts = status.get("counts", {})
    processes = status.get("processes", {})
    running = ",".join(
        name for name in ("cloud", "pipeline", "capture") if processes.get(name, {}).get("running")
    ) or "none"
    return (
        f"state={status.get('machine_state', 'UNKNOWN')} "
        f"running={running} "
        f"capture={int(counts.get('capture_rows', 0) or 0)} "
        f"pipeline={int(counts.get('pipeline_rows', 0) or 0)} "
        f"iq={int(counts.get('iq_files', 0) or 0)} "
        f"part={int(counts.get('part_files', 0) or 0)} "
        f"alarm={int(counts.get('alarm_rows', 0) or 0)} "
        f"cross={int(counts.get('cross_rows', 0) or 0)} "
        f"unknown={int(counts.get('unknown_rows', 0) or 0)}"
    )


def read_target_config(path: Path = TARGET_CONFIG_PATH) -> dict[str, Any]:
    text = read_text(path, "{}")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {"target_freqs": payload}


def _trim_mhz_text(value: Any) -> str:
    try:
        text = f"{float(value):.3f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return ""
    return text or "0"


def _configured_band_label_from_profile(profile_name: str, target_config: dict[str, Any] | None = None) -> str:
    profile = str(profile_name or "").strip()
    if not profile:
        return ""
    base = re.sub(r"_w\d+$", "", profile)
    match = re.fullmatch(r"Band_(\d+)", base)
    if not match:
        return ""

    bands = (target_config if target_config is not None else read_target_config()).get("bands", [])
    if not isinstance(bands, list):
        return ""
    index = int(match.group(1)) - 1
    if index < 0 or index >= len(bands):
        return ""
    band = bands[index]
    if not isinstance(band, dict):
        return ""

    start = band.get("start_freq")
    end = band.get("end_freq")
    start_text = _trim_mhz_text(start)
    end_text = _trim_mhz_text(end)
    if start_text and end_text:
        return f"{start_text}-{end_text} MHz"

    range_text = str(band.get("range", "")).strip()
    if range_text:
        return range_text if range_text.endswith("MHz") else f"{range_text} MHz"
    return ""


def _normalize_target_freqs(values: Any) -> list[str]:
    if isinstance(values, str):
        values = [item.strip() for item in values.replace("\n", ",").split(",") if item.strip()]
    if not isinstance(values, list):
        return []
    normalized: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = str(item).strip()
        if not text:
            continue
        if text.endswith(("M", "m")):
            text = text[:-1].strip()
        try:
            freq = f"{float(text):.3f}M"
        except ValueError:
            continue
        if freq not in seen:
            seen.add(freq)
            normalized.append(freq)
    return normalized


def _collect_manual_target_freqs(bands: Any) -> list[str]:
    if not isinstance(bands, list):
        return []
    freqs: list[str] = []
    for band in bands:
        if not isinstance(band, dict):
            continue
        mode = str(band.get("mode", "manual")).strip().lower() or "manual"
        if mode != "manual":
            continue
        points = band.get("monitor_points", band.get("points", band.get("target_freqs", [])))
        if isinstance(points, str):
            points = [item.strip() for item in points.replace("\n", ",").split(",") if item.strip()]
        if not isinstance(points, list):
            continue
        for point in points:
            value = point.get("frequency", point.get("value", point.get("mhz"))) if isinstance(point, dict) else point
            try:
                freq = f"{float(str(value).rstrip('Mm')):.3f}M"
            except (TypeError, ValueError):
                continue
            freqs.append(freq)
    return _normalize_target_freqs(freqs)


def write_target_config(config: dict[str, Any], path: Path = TARGET_CONFIG_PATH) -> None:
    current = read_target_config(path)
    current.update(config)
    bands = current.get("bands", [])
    manual_targets = _collect_manual_target_freqs(bands)
    if manual_targets:
        current["target_freqs"] = manual_targets
    elif isinstance(config.get("bands"), list):
        current["target_freqs"] = _normalize_target_freqs(config.get("target_freqs", []))
    else:
        current["target_freqs"] = _normalize_target_freqs(current.get("target_freqs", []))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_script(script: str, timeout: int = 180, child_run_id: str | None = None) -> dict[str, Any]:
    started = time.time()
    proc = subprocess.run(
        [str(SCRIPT_DIR / script), str(ENV_PATH)],
        cwd=str(PROJECT_DIR),
        env=build_child_env(child_run_id),
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
    )
    return {
        "returncode": proc.returncode,
        "elapsed_sec": round(time.time() - started, 3),
        "output": proc.stdout,
    }


def compact_result(result: dict[str, Any] | None) -> dict[str, Any] | None:
    if result is None:
        return None
    clean = dict(result)
    output = str(clean.get("output", ""))
    if len(output) > 4000:
        clean["output"] = output[-4000:]
        clean["output_truncated"] = True
    return clean


def get_operation_status() -> dict[str, Any]:
    with OPERATION_LOCK:
        status = dict(OPERATION)
    now = time.time()
    if status.get("running") and status.get("started_at"):
        status["elapsed_sec"] = round(now - float(status["started_at"]), 1)
    elif status.get("started_at") and status.get("finished_at"):
        status["elapsed_sec"] = round(float(status["finished_at"]) - float(status["started_at"]), 1)
    else:
        status["elapsed_sec"] = 0
    status["result"] = compact_result(status.get("result"))
    return status


def run_script_async(kind: str, script: str, timeout: int = 180, create_run_id: bool = False) -> dict[str, Any]:
    accepted_run_id = ""
    with OPERATION_LOCK:
        if OPERATION.get("running"):
            already_running = True
        else:
            already_running = False
            if create_run_id:
                accepted_run_id = generate_run_id()
            OPERATION.update({
                "running": True,
                "kind": kind,
                "started_at": time.time(),
                "finished_at": 0.0,
                "result": None,
                "error": "",
            })
    if already_running:
        return {"accepted": False, "reason": "operation already running", "operation": get_operation_status()}
    if accepted_run_id:
        set_current_run_id(accepted_run_id)

    def worker() -> None:
        result: dict[str, Any] | None = None
        error = ""
        try:
            result = run_script(script, timeout=timeout, child_run_id=accepted_run_id or None)
        except subprocess.TimeoutExpired as exc:
            error = f"command timeout: {exc}"
            result = {"returncode": 124, "elapsed_sec": timeout, "output": error}
        except Exception as exc:  # keep the control API alive even if startup fails
            error = str(exc)
            result = {"returncode": 1, "elapsed_sec": 0, "output": error}
        with OPERATION_LOCK:
            OPERATION.update({
                "running": False,
                "finished_at": time.time(),
                "result": result,
                "error": error,
            })

    threading.Thread(target=worker, daemon=True).start()
    return {"accepted": True, "operation": get_operation_status()}


def stop_one_process(name: str) -> dict[str, Any]:
    started = time.perf_counter()
    started_text = time.strftime("%Y-%m-%d %H:%M:%S")
    env = read_env()
    run_dir = PROJECT_DIR / env.get("RUN_DIR", "run")
    pid_file = run_dir / f"{name}.pid"
    output: list[str] = []
    if not pid_file.exists():
        return {"ok": True, "output": f"{name}: not running, no pid file\n"}
    pid = read_text(pid_file).strip()
    if not pid:
        pid_file.unlink(missing_ok=True)
        return {"ok": True, "output": f"{name}: empty pid file\n"}
    proc_path = Path(f"/proc/{pid}")

    def cleanup_later() -> None:
        cleanup_started = time.perf_counter()
        for _ in range(30):
            if not proc_path.exists():
                break
            time.sleep(0.1)
        force_killed = False
        if proc_path.exists():
            subprocess.run(["kill", "-9", pid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            force_killed = True
        pid_file.unlink(missing_ok=True)
        append_api_timing_log(
            f"[{started_text}] api=stop-process-finish name={name} pid={pid} "
            f"force_killed={int(force_killed)} cleanup_ms={int((time.perf_counter() - cleanup_started) * 1000)} "
            f"proc_alive={int(proc_path.exists())}"
        )

    if proc_path.exists():
        output.append(f"Stopping {name} pid={pid}")
        subprocess.run(["kill", pid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        sigterm_wait_started = time.perf_counter()
        for _ in range(4):
            if not proc_path.exists():
                break
            time.sleep(0.1)
        sigterm_wait_ms = int((time.perf_counter() - sigterm_wait_started) * 1000)
        if proc_path.exists():
            output.append(f"Stop requested for {name} pid={pid}, cleanup continues in background")
            threading.Thread(target=cleanup_later, daemon=True).start()
        else:
            pid_file.unlink(missing_ok=True)
            output.append(f"{name}: stopped")
        append_api_timing_log(
            f"[{started_text}] api=stop-process-request name={name} pid={pid} "
            f"sigterm_wait_ms={sigterm_wait_ms} total_ms={int((time.perf_counter() - started) * 1000)} "
            f"still_alive={int(proc_path.exists())}"
        )
    else:
        output.append(f"{name}: pid={pid} not running")
        append_api_timing_log(
            f"[{started_text}] api=stop-process-request name={name} pid={pid} "
            f"sigterm_wait_ms=0 total_ms={int((time.perf_counter() - started) * 1000)} still_alive=0"
        )
    return {"ok": True, "output": "\n".join(output) + "\n"}


def read_processes() -> dict[str, dict[str, Any]]:
    env = read_env()
    run_dir = PROJECT_DIR / env.get("RUN_DIR", "run")
    procs = {}
    for name in ("cloud", "pipeline", "capture"):
        pid_file = run_dir / f"{name}.pid"
        pid = read_text(pid_file).strip()
        running = bool(pid) and Path(f"/proc/{pid}").exists()
        started_at = process_started_at(pid) if running else 0.0
        procs[name] = {"running": running, "pid": pid, "started_at": started_at}
    return procs


def process_started_at(pid: str) -> float:
    if not pid:
        return 0.0
    try:
        stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        after_comm = stat_text.rsplit(")", 1)[1].strip().split()
        start_ticks = int(after_comm[19])
        clock_ticks = os.sysconf(os.sysconf_names.get("SC_CLK_TCK", "SC_CLK_TCK"))
        boot_time = 0.0
        with Path("/proc/stat").open("r", encoding="utf-8", errors="replace") as file:
            for line in file:
                if line.startswith("btime "):
                    boot_time = float(line.split()[1])
                    break
        return boot_time + (start_ticks / float(clock_ticks)) if boot_time else 0.0
    except (OSError, ValueError, IndexError):
        return 0.0


def get_machine_state(procs: dict[str, dict[str, Any]] | None = None) -> str:
    if get_operation_status().get("running"):
        return "BUSY"
    procs = procs or read_processes()
    cloud_running = bool(procs.get("cloud", {}).get("running"))
    pipeline_running = bool(procs.get("pipeline", {}).get("running"))
    capture_running = bool(procs.get("capture", {}).get("running"))
    if pipeline_running and capture_running:
        return "RUNNING"
    if pipeline_running and not capture_running:
        return "PAUSED_CAPTURE"
    if cloud_running and not pipeline_running and not capture_running:
        return "SERVICE_ONLY"
    return "STOPPED"


def config_change_block_reason() -> str:
    if get_operation_status().get("running"):
        return "operation is running"
    procs = read_processes()
    if procs.get("capture", {}).get("running"):
        return "capture is running"
    return ""


def tail_file(path: Path, lines: int = 80) -> str:
    if not path.exists():
        return ""
    max_lines = max(1, min(lines, 500))
    try:
        size = path.stat().st_size
        with path.open("rb") as file:
            if size > 131072:
                file.seek(max(0, size - 131072))
            data = file.read()
        text = data.decode("utf-8", errors="replace")
        return "\n".join(text.splitlines()[-max_lines:])
    except OSError:
        return ""


def count_text_rows(path: Path, skip_header: bool = False) -> int:
    if not path.exists():
        return 0
    try:
        stat = path.stat()
        key = f"{path}|skip_header={skip_header}"
        cached = CSV_ROW_CACHE.get(key)
        if cached and cached.get("mtime_ns") == stat.st_mtime_ns and cached.get("size") == stat.st_size:
            return int(cached.get("rows", 0))

        cached_size = int(cached.get("size", -1)) if cached else -1
        cached_lines = int(cached.get("lines", -1)) if cached else -1
        if cached and 0 <= cached_size <= stat.st_size and cached_lines >= 0:
            with path.open("rb") as file:
                file.seek(cached_size)
                appended = file.read()
            lines = cached_lines + appended.count(b"\n")
            if appended and not appended.endswith(b"\n"):
                lines += 1
        else:
            with path.open("rb") as file:
                data = file.read()
            lines = data.count(b"\n")
            if data and not data.endswith(b"\n"):
                lines += 1

        rows = max(0, lines - 1) if skip_header else lines
        CSV_ROW_CACHE[key] = {
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
            "lines": lines,
            "rows": rows,
        }
        return rows
    except OSError:
        return 0


def count_csv_rows(path: Path) -> int:
    return count_text_rows(path, skip_header=True)


def count_capture_ok_rows(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        stat = path.stat()
        key = str(path)
        cached = CAPTURE_OK_ROW_CACHE.get(key)
        if cached and cached.get("mtime_ns") == stat.st_mtime_ns and cached.get("size") == stat.st_size:
            return int(cached.get("rows", 0))

        rows = 0
        status_index = -1
        cached_size = int(cached.get("size", -1)) if cached else -1
        cached_status_index = int(cached.get("status_index", -1)) if cached else -1
        if cached and 0 <= cached_size <= stat.st_size and cached_status_index >= 0:
            rows = int(cached.get("rows", 0))
            status_index = cached_status_index
            with path.open("rb") as file:
                file.seek(cached_size)
                appended = file.read()
            text = appended.decode("utf-8", errors="replace")
            for row in csv.reader(text.splitlines()):
                if len(row) > status_index and row[status_index].strip().upper() == "OK":
                    rows += 1
        else:
            with path.open("r", encoding="utf-8-sig", newline="", errors="replace") as file:
                reader = csv.reader(file)
                header = next(reader, None)
                if not header:
                    rows = 0
                    status_index = 1
                else:
                    normalized = [item.strip().lower() for item in header]
                    if "status" not in normalized:
                        return count_csv_rows(path)
                    status_index = normalized.index("status")
                    rows = sum(
                        1
                        for row in reader
                        if len(row) > status_index and row[status_index].strip().upper() == "OK"
                    )

        CAPTURE_OK_ROW_CACHE[key] = {
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
            "rows": rows,
            "status_index": status_index,
        }
        return rows
    except OSError:
        return 0


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8-sig", newline="", errors="replace") as file:
            return [dict(row) for row in csv.DictReader(file) if row]
    except OSError:
        return []


def count_files(path: Path, pattern: str) -> int:
    if not path.exists():
        return 0
    key = f"{path}|{pattern}"
    now = time.time()
    cached = FILE_COUNT_CACHE.get(key)
    if cached and now - float(cached.get("time", 0)) < FILE_COUNT_CACHE_TTL_SEC:
        return int(cached.get("count", 0))
    suffix = pattern[1:] if pattern.startswith("*") else ""
    try:
        count = 0
        with os.scandir(path) as entries:
            for entry in entries:
                if entry.is_file() and (not suffix or entry.name.endswith(suffix)):
                    count += 1
        FILE_COUNT_CACHE[key] = {"time": now, "count": count}
        return count
    except OSError:
        return 0


def build_pipeline_progress(iq_dir: Path, result_table: Path, procs: dict[str, dict[str, Any]]) -> dict[str, Any]:
    result_rows = read_csv_rows(result_table)
    processed_files = {
        str(row.get("iq_file", "")).strip()
        for row in result_rows
        if str(row.get("iq_file", "")).strip().endswith(".iq")
    }
    latest_processed = ""
    for row in reversed(result_rows):
        candidate = str(row.get("iq_file", "")).strip()
        if candidate.endswith(".iq"):
            latest_processed = candidate
            break

    latest_processed_mtime = 0.0
    if latest_processed:
        try:
            latest_processed_mtime = Path(latest_processed).stat().st_mtime
        except OSError:
            latest_processed_mtime = 0.0

    pipeline_started_at = float(procs.get("pipeline", {}).get("started_at", 0.0) or 0.0)
    cutoff = max(0.0, pipeline_started_at - 2.0)
    pending = []
    complete_since_start = 0
    try:
        iq_files = sorted(iq_dir.glob("*.iq"), key=lambda p: p.stat().st_mtime)
    except OSError:
        iq_files = []

    for path in iq_files:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if cutoff and mtime < cutoff:
            continue
        complete_since_start += 1
        path_text = str(path)
        if path_text in processed_files:
            continue
        if latest_processed_mtime and mtime <= latest_processed_mtime:
            continue
        pending.append(path_text)

    return {
        "processed_iq_files": len(processed_files),
        "complete_iq_since_pipeline_start": complete_since_start,
        "pending_iq_files": len(pending),
        "latest_processed_iq_file": latest_processed,
        "latest_pending_iq_file": pending[-1] if pending else "",
        "pipeline_started_at": round(pipeline_started_at, 3) if pipeline_started_at else 0.0,
    }


def get_disk_status(path: Path = PROJECT_DIR) -> dict[str, Any]:
    usage = shutil.disk_usage(path)
    total = int(usage.total)
    used = int(usage.used)
    free = int(usage.free)
    used_percent = round((used / total) * 100, 1) if total else 0.0
    return {
        "path": str(path),
        "total_bytes": total,
        "used_bytes": used,
        "free_bytes": free,
        "used_percent": used_percent,
        "free_gb": round(free / (1024 ** 3), 2),
    }


def read_recent_csv_rows(path: Path, max_rows: int = 200) -> list[dict[str, str]]:
    if not path.exists():
        return []
    try:
        stat = path.stat()
        with path.open("rb") as file:
            header = file.readline().decode("utf-8-sig", errors="replace")
            if not header:
                return []
            body_start = file.tell()
            tail_bytes = min(max(65536, max_rows * 768), 1024 * 1024)
            seek_pos = max(body_start, stat.st_size - tail_bytes)
            file.seek(seek_pos)
            text = file.read().decode("utf-8", errors="replace")
        lines = text.splitlines()
        if seek_pos > body_start and lines:
            lines = lines[1:]
        data_lines = [line for line in lines if line.strip()][-max_rows:]
        if not data_lines:
            return []
        reader = csv.DictReader(data_lines, fieldnames=next(csv.reader([header])))
        return [dict(row) for row in reader if row]
    except OSError:
        return []


def build_monitor_snapshot(
    cross_table: Path,
    alarm_table: Path,
    window_table: Path | None = None,
    active_processing_iq_file: str = "",
    window_files_default: int = 5,
) -> dict[str, Any]:
    target_config = read_target_config()

    def safe_float(value: Any, default: float = 0.0) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    def safe_int(value: Any, default: int = 0) -> int:
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default

    def segment_index(path_text: str, window_files: int) -> int:
        match = re.search(r"_seg(\d+)", str(path_text or ""))
        if not match:
            return 0
        try:
            value = int(match.group(1))
        except ValueError:
            return 0
        if value <= 0:
            return 0
        return ((value - 1) % max(1, window_files)) + 1

    def round_key(path_text: str) -> str:
        return re.sub(r"_seg\d+(?=\.iq$)", "", str(path_text or ""))

    def band_label_from_iq_file(iq_file: str) -> str:
        window = build_iq_window_from_path(iq_file, True)
        configured_label = _configured_band_label_from_profile(str(window.get("profile_name", "") or ""), target_config)
        if configured_label:
            return configured_label
        lower = int(window.get("lower_hz", 0) or 0)
        upper = int(window.get("upper_hz", 0) or 0)
        if lower <= 0 or upper <= 0:
            return ""
        return f"{lower / 1_000_000.0:.0f}-{upper / 1_000_000.0:.0f} MHz"

    def stat_key(path: Path) -> tuple[int, int]:
        try:
            stat = path.stat()
            return int(stat.st_mtime_ns), int(stat.st_size)
        except OSError:
            return 0, 0

    cache_key = (str(cross_table), stat_key(cross_table), str(alarm_table), stat_key(alarm_table), int(window_files_default))
    now = time.time()
    if MONITOR_CACHE.get("key") == cache_key and now - float(MONITOR_CACHE.get("time", 0.0)) < MONITOR_CACHE_TTL_SEC:
        return MONITOR_CACHE.get("value", {"frequencies": {}})

    cross_rows = read_recent_csv_rows(cross_table, max_rows=500)
    alarm_rows = read_recent_csv_rows(alarm_table, max_rows=500)
    grouped: dict[str, deque[dict[str, Any]]] = {}
    for row in cross_rows:
        freq_text = str(row.get("frequency_hz", "")).strip()
        if not freq_text:
            continue
        try:
            freq_hz = int(round(float(freq_text)))
        except ValueError:
            continue
        key = str(freq_hz)
        window_files = max(1, safe_int(row.get("window_files") or window_files_default, window_files_default))
        max_prob = safe_float(row.get("max_prob"), -1.0)
        if max_prob < 0:
            continue
        iq_file = row.get("iq_file", "")
        iq_round_key = round_key(iq_file)
        bucket = grouped.setdefault(key, deque(maxlen=window_files))
        if bucket and bucket[-1].get("round_key") != iq_round_key:
            bucket.clear()
        bucket.append({
            "time": row.get("event_time_local", ""),
            "iq_file": iq_file,
            "round_key": iq_round_key,
            "audio_file": row.get("audio_file", ""),
            "segment_index": segment_index(iq_file, window_files),
            "segment_bad": str(row.get("segment_bad", "0")) == "1",
            "bad_windows": safe_int(row.get("bad_windows")),
            "total_windows": safe_int(row.get("total_windows")),
            "max_prob": max_prob,
            "consecutive_bad_iq": safe_int(row.get("consecutive_bad_iq")),
            "required_consecutive_bad_iq": safe_int(row.get("required_consecutive_bad_iq")),
            "window_files": window_files,
            "bad_ratio": safe_float(row.get("bad_ratio")),
            "decision": row.get("decision", ""),
            "triggered": str(row.get("triggered", "0")) == "1",
        })

    detailed_windows: dict[str, dict[str, Any]] = {}
    if window_table is not None:
        detailed_windows = build_window_detail_snapshot(window_table, active_processing_iq_file, window_files_default)

    latest_alarm: dict[str, dict[str, Any]] = {}
    for row in alarm_rows:
        freq_text = str(row.get("frequency_hz", "")).strip()
        if not freq_text:
            continue
        try:
            freq_hz = int(round(float(freq_text)))
        except ValueError:
            continue
        latest_alarm[str(freq_hz)] = {
            "time": row.get("event_time_local", ""),
            "decision": row.get("decision", ""),
            "bad_windows": safe_int(row.get("bad_windows")),
            "total_windows": safe_int(row.get("total_windows")),
            "max_consecutive_bad_windows": safe_int(row.get("max_consecutive_bad_windows")),
            "max_prob": safe_float(row.get("max_prob")),
        }

    frequencies = {}
    keys = set(grouped) | set(latest_alarm) | set(detailed_windows)
    for key in keys:
        detail = detailed_windows.get(key, {})
        cross_windows = list(grouped.get(key, []))
        latest_cross = cross_windows[-1] if cross_windows else {}
        windows = cross_windows or list(detail.get("windows", []))
        decision = latest_cross.get("decision") or detail.get("decision") or latest_alarm.get(key, {}).get("decision", "")
        freq_hz = int(key)
        window_files = int(latest_cross.get("window_files", detail.get("window_files", window_files_default)) or window_files_default)
        round_id = str(latest_cross.get("round_key") or detail.get("iq_file", "") or latest_cross.get("iq_file", ""))
        if not round_id and windows:
            round_id = round_key(str(windows[-1].get("iq_file", "")))
        if not round_id:
            round_id = key
        band_label = band_label_from_iq_file(str(latest_cross.get("iq_file", "") or detail.get("iq_file", "") or (windows[-1].get("iq_file", "") if windows else "")))
        complete = len(windows) >= window_files
        filled_indexes = [max(0, int(window.get("segment_index", 0)) - 1) for window in windows if int(window.get("segment_index", 0)) > 0]
        current_index = min((max(filled_indexes) + 1) if filled_indexes else 0, max(0, window_files - 1))
        window_states = ["WAITING"] * max(1, window_files)
        for window in windows:
            idx = int(window.get("segment_index", 0)) - 1
            if idx < 0 or idx >= len(window_states):
                continue
            window_states[idx] = "ALARM" if bool(window.get("segment_bad")) else "NORMAL"
        if not complete and 0 <= current_index < len(window_states) and window_states[current_index] == "WAITING":
            window_states[current_index] = "PENDING"
        bad_count = sum(1 for state in window_states if state == "ALARM")
        bad_ratio = float(latest_cross.get("bad_ratio", detail.get("bad_ratio", 0.60)) or 0.60)
        threshold = max(1, int(math.ceil(window_files * bad_ratio)))
        is_round_alarm = bad_count >= threshold
        frequencies[key] = {
            "frequency_hz": freq_hz,
            "frequency_mhz": round(freq_hz / 1_000_000.0, 6),
            "round_id": round_id,
            "current_band": band_label,
            "current_window_index": current_index,
            "window_states": window_states,
            "bad_count": bad_count,
            "is_round_alarm": is_round_alarm,
            "decision": decision,
            "triggered": is_round_alarm or decision == "ALARM",
            "consecutive_bad_iq": latest_cross.get("consecutive_bad_iq", detail.get("consecutive_bad_iq", 0)),
            "required_consecutive_bad_iq": latest_cross.get("required_consecutive_bad_iq", detail.get("required_consecutive_bad_iq", 0)),
            "window_files": window_files,
            "windows": windows,
            "latest_yamnet": latest_alarm.get(key, {}),
        }
    current_round_id = ""
    current_band = ""
    if active_processing_iq_file:
        current_round_id = round_key(active_processing_iq_file)
        current_band = band_label_from_iq_file(active_processing_iq_file)
    elif frequencies:
        first = next(iter(frequencies.values()))
        current_round_id = str(first.get("round_id", ""))
        current_band = str(first.get("current_band", ""))
    value = {
        "round_id": current_round_id,
        "current_band": current_band,
        "frequencies": frequencies,
    }
    MONITOR_CACHE.update({"key": cache_key, "time": now, "value": value})
    return value


def build_active_capture(capture_log: Path, capture_running: bool) -> dict[str, Any]:
    if not capture_running:
        return {"running": False}
    rows = read_recent_csv_rows(capture_log, max_rows=20)
    for row in reversed(rows):
        if str(row.get("status", "")).upper() != "OK":
            continue
        try:
            center = float(row.get("center_freq_hz") or 0)
            sample_rate = float(row.get("sample_rate_hz") or 0)
        except ValueError:
            continue
        half = sample_rate / 2.0
        return {
            "running": True,
            "time": row.get("time", ""),
            "iq_file": row.get("iq_file", ""),
            "profile_name": row.get("profile_name", ""),
            "center_freq_hz": int(round(center)),
            "sample_rate_hz": int(round(sample_rate)),
            "lower_hz": int(round(center - half)),
            "upper_hz": int(round(center + half)),
        }
    return {"running": True}


def build_iq_window_from_path(iq_file: str, running: bool = True) -> dict[str, Any]:
    if not iq_file:
        return {"running": False}
    name = Path(iq_file).name
    center_match = re.search(r"_fc(\d+)", name)
    sample_match = re.search(r"_fs(\d+)", name)
    if not center_match or not sample_match:
        return {"running": bool(running), "iq_file": iq_file}
    try:
        center = int(center_match.group(1))
        sample_rate = int(sample_match.group(1))
    except ValueError:
        return {"running": bool(running), "iq_file": iq_file}
    half = sample_rate / 2.0
    profile_name = ""
    if name.startswith("live_") and "_fc" in name:
        profile_name = name[len("live_"):].split("_fc", 1)[0]
    return {
        "running": bool(running),
        "iq_file": iq_file,
        "profile_name": profile_name,
        "center_freq_hz": center,
        "sample_rate_hz": sample_rate,
        "lower_hz": int(round(center - half)),
        "upper_hz": int(round(center + half)),
    }


def build_result_logs(
    cross_table: Path,
    result_table: Path | None = None,
    max_rows: int = 20,
) -> list[dict[str, Any]]:
    target_config = read_target_config()

    def safe_frequency_hz(value: Any) -> int:
        try:
            return int(round(float(str(value).strip())))
        except (TypeError, ValueError):
            return 0

    def segment_index(path_text: str) -> int:
        match = re.search(r"_seg(\d+)", str(path_text or ""))
        if not match:
            return 0
        try:
            return int(match.group(1))
        except ValueError:
            return 0

    def band_label_from_iq_file(iq_file: str) -> str:
        window = build_iq_window_from_path(iq_file, True)
        configured_label = _configured_band_label_from_profile(str(window.get("profile_name", "") or ""), target_config)
        if configured_label:
            return configured_label
        lower = int(window.get("lower_hz", 0) or 0)
        upper = int(window.get("upper_hz", 0) or 0)
        if lower <= 0 or upper <= 0:
            return ""
        return f"{lower / 1_000_000.0:.0f}-{upper / 1_000_000.0:.0f} MHz"

    rows = read_recent_csv_rows(cross_table, max_rows=max(50, max_rows * 3))
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str, str]] = set()
    for row in rows:
        freq_hz = safe_frequency_hz(row.get("frequency_hz", ""))
        if freq_hz <= 0:
            continue
        iq_file = str(row.get("iq_file", "") or "")
        decision = str(row.get("decision", "") or "").strip().upper()
        if decision not in {"NORMAL", "ALARM"}:
            decision = "ALARM" if str(row.get("segment_bad", "0")) == "1" else "NORMAL"
        window_bad = str(row.get("segment_bad", "0")) == "1"
        window_result = "ALARM" if window_bad else "NORMAL"
        is_round_alarm = (
            str(row.get("band_alarm_in_round", "0")) == "1"
            or decision == "ALARM"
        )
        alarm_triggered = str(row.get("triggered", "0")) == "1"
        event_time = str(row.get("event_time_local", "") or "")
        key = (event_time, freq_hz, iq_file, window_result)
        if key in seen:
            continue
        seen.add(key)
        items.append(
            {
                "time": event_time,
                "band": band_label_from_iq_file(iq_file),
                "frequency_hz": freq_hz,
                "frequency_mhz": round(freq_hz / 1_000_000.0, 6),
                "result": window_result,
                "status_text": "异常" if window_bad else "正常",
                "round_result": "ALARM" if is_round_alarm else "NORMAL",
                "is_round_alarm": is_round_alarm,
                "alarm_triggered": alarm_triggered,
                "bad_count": int(float(row.get("band_bad_windows", 0) or 0)),
                "window_count": int(float(row.get("band_window_count", 0) or 0)),
                "alarm_threshold": int(float(row.get("band_alarm_threshold", 0) or 0)),
                "segment_index": segment_index(iq_file),
            }
        )

    if result_table is not None:
        pipeline_rows = read_recent_csv_rows(result_table, max_rows=max(80, max_rows * 4))
        for row in pipeline_rows:
            decision = str(row.get("decision", "") or "").strip().upper()
            note = str(row.get("note", "") or "")
            if decision != "NO_SIGNAL" or "auto band" not in note.lower():
                continue
            iq_file = str(row.get("iq_file", "") or "")
            timestamp_match = re.search(r"_(\d{8})_(\d{6})(?:_|\.iq$)", Path(iq_file).name)
            if not timestamp_match:
                continue
            try:
                event_time = datetime.strptime(
                    "".join(timestamp_match.groups()),
                    "%Y%m%d%H%M%S",
                ).astimezone().isoformat(timespec="seconds")
            except ValueError:
                continue
            key = (event_time, 0, iq_file, decision)
            if key in seen:
                continue
            seen.add(key)
            items.append(
                {
                    "time": event_time,
                    "band": band_label_from_iq_file(iq_file),
                    "frequency_hz": 0,
                    "frequency_mhz": None,
                    "result": "NO_SIGNAL",
                    "status_text": "无信号",
                    "segment_index": segment_index(iq_file),
                }
            )
    items.sort(key=lambda item: str(item.get("time", "")))
    return items[-max_rows:]


def build_window_detail_snapshot(
    window_table: Path,
    active_processing_iq_file: str = "",
    window_files_default: int = 5,
) -> dict[str, dict[str, Any]]:
    def safe_float(value: Any, default: float = 0.0) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    def safe_int(value: Any, default: int = 0) -> int:
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default

    def stat_key(path: Path) -> tuple[int, int]:
        try:
            stat = path.stat()
            return int(stat.st_mtime_ns), int(stat.st_size)
        except OSError:
            return 0, 0

    cache_key = (str(window_table), stat_key(window_table), str(active_processing_iq_file), int(window_files_default))
    now = time.time()
    if MONITOR_CACHE.get("window_key") == cache_key and now - float(MONITOR_CACHE.get("window_time", 0.0)) < MONITOR_CACHE_TTL_SEC:
        cached = MONITOR_CACHE.get("window_value", {})
        return cached if isinstance(cached, dict) else {}

    rows = read_recent_csv_rows(window_table, max_rows=1000)
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        freq_text = str(row.get("frequency_hz", "")).strip()
        iq_file = str(row.get("iq_file", "")).strip()
        if not freq_text or not iq_file:
            continue
        try:
            freq_hz = int(round(float(freq_text)))
        except ValueError:
            continue
        window_index = safe_int(row.get("window_index") or row.get("segment_index"))
        if window_index <= 0:
            continue
        key = str(freq_hz)
        session_bucket = grouped.setdefault(key, {})
        bucket = session_bucket.setdefault(
            iq_file,
            {
                "time": "",
                "iq_file": iq_file,
                "window_files": max(1, safe_int(row.get("segment_total_windows") or row.get("total_windows") or window_files_default, window_files_default)),
                "rows": [],
            },
        )
        bucket["time"] = max(str(bucket.get("time", "")), str(row.get("event_time_local", "")))
        bucket["rows"].append(
            {
                "window_index": window_index,
                "window_prob": safe_float(row.get("window_prob"), safe_float(row.get("segment_max_prob"), 0.0)),
                "window_alarm": str(row.get("window_alarm", "0")) == "1",
                "segment_bad": str(row.get("segment_bad", "0")) == "1",
                "segment_bad_windows": safe_int(row.get("segment_bad_windows") or row.get("bad_windows")),
                "segment_total_windows": safe_int(row.get("segment_total_windows") or row.get("total_windows")),
                "segment_max_consecutive_bad_windows": safe_int(row.get("segment_max_consecutive_bad_windows")),
                "segment_max_prob": safe_float(row.get("segment_max_prob"), safe_float(row.get("window_prob"), 0.0)),
                "decision": row.get("decision", ""),
                "audio_file": row.get("audio_file", ""),
                "time": row.get("event_time_local", ""),
            }
        )

    selected: dict[str, dict[str, Any]] = {}
    for key, sessions in grouped.items():
        if not sessions:
            continue
        chosen = None
        if active_processing_iq_file and active_processing_iq_file in sessions:
            chosen = sessions[active_processing_iq_file]
        else:
            chosen = max(
                sessions.values(),
                key=lambda item: (str(item.get("time", "")), len(item.get("rows", []))),
            )
        rows_for_session = sorted(chosen.get("rows", []), key=lambda item: int(item.get("window_index", 0)))
        windows = []
        for row in rows_for_session:
            windows.append(
                {
                    "time": row.get("time", ""),
                    "iq_file": chosen.get("iq_file", ""),
                    "audio_file": row.get("audio_file", ""),
                    "segment_index": int(row.get("window_index", 0)),
                    "segment_bad": bool(row.get("segment_bad") or row.get("window_alarm")),
                    "bad_windows": int(row.get("segment_bad_windows", 0)),
                    "total_windows": int(row.get("segment_total_windows", 0)),
                    "max_prob": float(row.get("segment_max_prob", 0.0)),
                    "consecutive_bad_iq": 0,
                    "required_consecutive_bad_iq": 0,
                    "window_files": int(chosen.get("window_files", window_files_default)),
                    "decision": row.get("decision", ""),
                    "triggered": False,
                }
            )
        selected[key] = {
            "frequency_hz": int(key),
            "frequency_mhz": round(int(key) / 1_000_000.0, 6),
            "decision": windows[-1].get("decision", "") if windows else "",
            "triggered": any(bool(window.get("segment_bad")) for window in windows),
            "consecutive_bad_iq": 0,
            "required_consecutive_bad_iq": 0,
            "window_files": int(chosen.get("window_files", window_files_default)),
            "windows": windows,
            "latest_yamnet": {},
        }

    MONITOR_CACHE.update({"window_key": cache_key, "window_time": now, "window_value": selected})
    return selected


def find_am_dir() -> Path:
    candidates = sorted(PROJECT_DIR.glob("am*"))
    for directory in candidates:
        if directory.is_dir() and (directory / "local_alarm_cloud.py").is_file():
            return directory
    return candidates[0] if candidates else PROJECT_DIR


def get_status(include_logs: bool = True, include_monitor: bool = False) -> dict[str, Any]:
    env = read_env()
    am_dir = find_am_dir()
    iq_dir = PROJECT_DIR / env.get("IQ_DIR", "rtl_iq_capture_windows/iq_output")
    log_dir = PROJECT_DIR / env.get("LOG_DIR", "logs")
    result_table = PROJECT_DIR / env.get("RESULT_TABLE", "")
    alarm_table = PROJECT_DIR / env.get("ALARM_TABLE", "")
    alarm_window_table = PROJECT_DIR / env.get("ALARM_WINDOW_TABLE", "")
    cross_table = PROJECT_DIR / env.get("CROSS_IQ_TABLE", "")
    unknown_table = PROJECT_DIR / env.get("UNKNOWN_FREQ_TABLE", "")
    if str(result_table) == str(PROJECT_DIR):
        result_table = am_dir / "multi_am_pipeline_results.csv"
    if str(alarm_table) == str(PROJECT_DIR):
        alarm_table = am_dir / "yamnet_alarm_results.csv"
    if str(alarm_window_table) == str(PROJECT_DIR):
        alarm_window_table = am_dir / "yamnet_window_results.csv"
    if str(cross_table) == str(PROJECT_DIR):
        cross_table = am_dir / "cross_iq_alarm_results.csv"
    if str(unknown_table) == str(PROJECT_DIR):
        unknown_table = am_dir / "unknown_detected_freqs.csv"

    procs = read_processes()
    progress = build_pipeline_progress(iq_dir, result_table, procs)

    status = {
        "project_dir": str(PROJECT_DIR),
        "run_id": get_current_run_id(),
        "machine_state": get_machine_state(procs),
        "env": env,
        "target_config": read_target_config(),
        "processes": procs,
        "disk": get_disk_status(PROJECT_DIR),
        "operation": get_operation_status(),
        "active_capture": build_active_capture(iq_dir / "capture_log.csv", bool(procs.get("capture", {}).get("running"))),
        "active_processing": build_iq_window_from_path(
            str(progress.get("latest_processed_iq_file", "")),
            bool(procs.get("pipeline", {}).get("running")),
        ),
        "latest_alarm_artifact": latest_alarm_artifact(am_dir),
        "counts": {
            "iq_files": count_files(iq_dir, "*.iq"),
            "part_files": count_files(iq_dir, "*.part") + count_files(iq_dir, "*.iq.part"),
            "capture_rows": count_capture_ok_rows(iq_dir / "capture_log.csv"),
            "pipeline_rows": count_csv_rows(result_table),
            "alarm_rows": count_csv_rows(alarm_table),
            "cross_rows": count_csv_rows(cross_table),
            "unknown_rows": count_csv_rows(unknown_table),
            "event_rows": count_text_rows(am_dir / "local_alarm_events.jsonl"),
            **progress,
        },
    }
    if include_monitor:
        status["monitor"] = build_monitor_snapshot(
            cross_table,
            alarm_table,
            alarm_window_table,
            str(status.get("active_processing", {}).get("iq_file", "")),
            int(float(env.get("CROSS_IQ_WINDOW_FILES", "5") or 5)),
        )
    if include_logs:
        status["logs"] = {
            "pipeline": tail_file(log_dir / "pipeline.log", 80),
            "capture": tail_file(log_dir / "capture.log", 60),
            "cloud": tail_file(log_dir / "cloud.log", 40),
            "events": tail_file(am_dir / "local_alarm_events.jsonl", 20),
        }
    return status


def latest_processed_iq_file(result_table: Path) -> str:
    for row in reversed(read_recent_csv_rows(result_table, max_rows=120)):
        candidate = str(row.get("iq_file", "")).strip()
        if candidate.endswith(".iq"):
            return candidate
    return ""


def get_realtime_status(include_monitor: bool = True) -> dict[str, Any]:
    env = read_env()
    am_dir = find_am_dir()
    iq_dir = PROJECT_DIR / env.get("IQ_DIR", "rtl_iq_capture_windows/iq_output")
    result_table = PROJECT_DIR / env.get("RESULT_TABLE", "")
    alarm_table = PROJECT_DIR / env.get("ALARM_TABLE", "")
    alarm_window_table = PROJECT_DIR / env.get("ALARM_WINDOW_TABLE", "")
    cross_table = PROJECT_DIR / env.get("CROSS_IQ_TABLE", "")
    if str(result_table) == str(PROJECT_DIR):
        result_table = am_dir / "multi_am_pipeline_results.csv"
    if str(alarm_table) == str(PROJECT_DIR):
        alarm_table = am_dir / "yamnet_alarm_results.csv"
    if str(alarm_window_table) == str(PROJECT_DIR):
        alarm_window_table = am_dir / "yamnet_window_results.csv"
    if str(cross_table) == str(PROJECT_DIR):
        cross_table = am_dir / "cross_iq_alarm_results.csv"

    procs = read_processes()
    capture_rows = count_capture_ok_rows(iq_dir / "capture_log.csv")
    pipeline_rows = count_csv_rows(result_table)
    progress = build_pipeline_progress(iq_dir, result_table, procs)
    iq_files = count_files(iq_dir, "*.iq")
    part_files = count_files(iq_dir, "*.part") + count_files(iq_dir, "*.iq.part")
    active_processing = build_iq_window_from_path(
        str(progress.get("latest_processed_iq_file", "")),
        bool(procs.get("pipeline", {}).get("running")),
    )
    status = {
        "project_dir": str(PROJECT_DIR),
        "run_id": get_current_run_id(),
        "machine_state": get_machine_state(procs),
        "env": env,
        "target_config": read_target_config(),
        "processes": procs,
        "operation": get_operation_status(),
        "counts": {
            "iq_files": iq_files,
            "part_files": part_files,
            "capture_rows": capture_rows,
            "pipeline_rows": pipeline_rows,
            **progress,
        },
        "active_capture": build_active_capture(
            iq_dir / "capture_log.csv",
            bool(procs.get("capture", {}).get("running")),
        ),
        "active_processing": active_processing,
        "result_logs": build_result_logs(cross_table, result_table, max_rows=20),
    }
    if include_monitor:
        status["monitor"] = build_monitor_snapshot(
            cross_table,
            alarm_table,
            alarm_window_table,
            str(active_processing.get("iq_file", "")),
            int(float(env.get("CROSS_IQ_WINDOW_FILES", "5") or 5)),
        )
    return status


def get_results_status() -> dict[str, Any]:
    env = read_env()
    am_dir = find_am_dir()
    result_table = PROJECT_DIR / env.get("RESULT_TABLE", "")
    cross_table = PROJECT_DIR / env.get("CROSS_IQ_TABLE", "")
    if str(result_table) == str(PROJECT_DIR):
        result_table = am_dir / "multi_am_pipeline_results.csv"
    if str(cross_table) == str(PROJECT_DIR):
        cross_table = am_dir / "cross_iq_alarm_results.csv"
    procs = read_processes()
    return {
        "run_id": get_current_run_id(),
        "machine_state": get_machine_state(procs),
        "processes": {
            name: {
                "running": bool(info.get("running")),
                "pid": str(info.get("pid", "")),
            }
            for name, info in procs.items()
            if isinstance(info, dict)
        },
        "result_logs": build_result_logs(cross_table, result_table, max_rows=20),
        "latest_alarm_artifact": latest_alarm_artifact(am_dir),
    }


def get_status_cached(include_logs: bool = True, include_monitor: bool = False) -> dict[str, Any]:
    key = (bool(include_logs), bool(include_monitor))
    now = time.time()
    ttl = 1.5 if include_monitor else 1.0
    cached = STATUS_CACHE.get(key)
    if cached and now - float(cached.get("time", 0.0)) < ttl:
        return cached["value"]

    acquired = STATUS_BUILD_LOCK.acquire(blocking=False)
    if not acquired:
        if cached:
            return cached["value"]
        with STATUS_BUILD_LOCK:
            cached = STATUS_CACHE.get(key)
            if cached:
                return cached["value"]
            status = get_status(include_logs=include_logs, include_monitor=include_monitor)
            STATUS_CACHE[key] = {"time": time.time(), "value": status}
            return status

    try:
        status = get_status(include_logs=include_logs, include_monitor=include_monitor)
        STATUS_CACHE[key] = {"time": time.time(), "value": status}
        return status
    finally:
        STATUS_BUILD_LOCK.release()


def get_realtime_status_cached(include_monitor: bool = True) -> dict[str, Any]:
    key = ("lite", bool(include_monitor))
    now = time.time()
    cached = STATUS_CACHE.get(key)
    if cached and now - float(cached.get("time", 0.0)) < 0.45:
        return cached["value"]

    acquired = STATUS_BUILD_LOCK.acquire(blocking=False)
    if not acquired:
        if cached:
            return cached["value"]
        with STATUS_BUILD_LOCK:
            cached = STATUS_CACHE.get(key)
            if cached:
                return cached["value"]
            status = get_realtime_status(include_monitor=include_monitor)
            STATUS_CACHE[key] = {"time": time.time(), "value": status}
            return status

    try:
        status = get_realtime_status(include_monitor=include_monitor)
        STATUS_CACHE[key] = {"time": time.time(), "value": status}
        return status
    finally:
        STATUS_BUILD_LOCK.release()


def get_results_status_cached() -> dict[str, Any]:
    key = ("results",)
    now = time.time()
    cached = STATUS_CACHE.get(key)
    if cached and now - float(cached.get("time", 0.0)) < 0.45:
        return cached["value"]

    acquired = STATUS_BUILD_LOCK.acquire(blocking=False)
    if not acquired:
        if cached:
            return cached["value"]
        with STATUS_BUILD_LOCK:
            cached = STATUS_CACHE.get(key)
            if cached:
                return cached["value"]
            status = get_results_status()
            STATUS_CACHE[key] = {"time": time.time(), "value": status}
            return status

    try:
        status = get_results_status()
        STATUS_CACHE[key] = {"time": time.time(), "value": status}
        return status
    finally:
        STATUS_BUILD_LOCK.release()


def alarm_artifact_root(env: dict[str, str] | None = None) -> Path:
    values = env if env is not None else read_env()
    am_dir = find_am_dir()
    configured = str(values.get("ALARM_ARTIFACT_DIR", "")).strip()
    if configured:
        root = PROJECT_DIR / configured
        if root == PROJECT_DIR:
            root = am_dir / "alarm_archive"
    else:
        root = am_dir / "alarm_archive"
    return root.resolve()


def load_alarm_artifact(event_id: str) -> tuple[Path, dict[str, Any]]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", event_id):
        raise FileNotFoundError("invalid artifact id")
    root = alarm_artifact_root()
    directory = (root / event_id).resolve()
    if directory.parent != root or not directory.is_dir():
        raise FileNotFoundError("artifact not found")
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError("artifact manifest not found")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid artifact manifest: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ValueError("invalid artifact manifest")
    return directory, manifest


def latest_alarm_artifact(am_dir: Path) -> dict[str, Any]:
    event_path = am_dir / "local_alarm_events.jsonl"
    try:
        lines = event_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    for line in reversed(lines[-50:]):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        artifact = event.get("artifact")
        if not isinstance(artifact, dict) or not artifact.get("ready") or not artifact.get("event_id"):
            continue
        event_id = str(artifact["event_id"])
        return {
            "event_id": event_id,
            "event_type": event.get("event_type", ""),
            "event_time_text": event.get("event_time_text", ""),
            "iq_file": artifact.get("iq_file", ""),
            "iq_size_bytes": artifact.get("iq_size_bytes", 0),
            "iq_sha256": artifact.get("iq_sha256", ""),
            "file_count": artifact.get("file_count", 0),
            "ready": True,
            "manifest_path": f"/api/alarm-artifacts/{event_id}",
            "download_path": f"/api/alarm-artifacts/{event_id}/download",
            "metadata_path": f"/api/alarm-artifacts/{event_id}/metadata",
        }
    return {}


class Handler(BaseHTTPRequestHandler):
    server_version = "OrangePiVHFControl/1.0"

    def _token_ok(self) -> bool:
        token = getattr(self.server, "control_token", "")
        return not token or self.headers.get("X-Control-Token", "") == token

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Control-Token")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, path: Path, content_type: str, download_name: str) -> None:
        size = path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        with path.open("rb") as stream:
            while True:
                chunk = stream.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
                time.sleep(0.002)

    def _send_events(
        self,
        include_logs: bool,
        include_monitor: bool,
        interval_sec: float,
        lite: bool = False,
        results_only: bool = False,
    ) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        cycle = 0
        while True:
            cycle += 1
            cycle_started = time.perf_counter()
            status_started = time.perf_counter()
            if results_only:
                status = get_results_status_cached()
            elif lite:
                status = get_realtime_status_cached(include_monitor=include_monitor)
            else:
                status = get_status_cached(include_logs=include_logs, include_monitor=include_monitor)
            status_ms = int((time.perf_counter() - status_started) * 1000)
            encode_started = time.perf_counter()
            payload = {
                "ok": True,
                "time": time.time(),
                "status": status,
            }
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            encode_ms = int((time.perf_counter() - encode_started) * 1000)
            raw = f"event: status\ndata: {data}\n\n".encode("utf-8")
            payload_bytes = len(raw)
            send_started = time.perf_counter()
            try:
                self.wfile.write(raw)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                break
            send_ms = int((time.perf_counter() - send_started) * 1000)
            total_ms = int((time.perf_counter() - cycle_started) * 1000)
            append_api_timing_log(
                f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] api=events cycle={cycle} "
                f"status_ms={status_ms} encode_ms={encode_ms} "
                f"send_ms={send_ms} total_ms={total_ms} "
                f"payload_bytes={payload_bytes} "
                f"payload_kb={payload_bytes / 1024:.2f} "
                f"interval_sec={interval_sec:.3f} "
                f"logs={int(include_logs)} monitor={int(include_monitor)} "
                f"lite={int(lite)} results={int(results_only)} "
                f"{brief_status_text(status)}"
            )
            time.sleep(interval_sec)

    def _json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        payload = json.loads(raw or "{}")
        return payload if isinstance(payload, dict) else {}

    def do_OPTIONS(self) -> None:
        self._send(200, {"ok": True})

    def do_GET(self) -> None:
        if not self._token_ok():
            self._send(401, {"ok": False, "error": "invalid token"})
            return
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/api/health":
                self._send(200, {"ok": True, "time": time.time()})
            elif parsed.path == "/api/status":
                query = parse_qs(parsed.query)
                logs_arg = query.get("logs", ["1"])[0].lower()
                include_logs = logs_arg not in {"0", "false", "no", "off"}
                monitor_arg = query.get("monitor", ["0"])[0].lower()
                include_monitor = monitor_arg in {"1", "true", "yes", "on"}
                lite_arg = query.get("lite", ["0"])[0].lower()
                lite = lite_arg in {"1", "true", "yes", "on"}
                results_arg = query.get("results", ["0"])[0].lower()
                results_only = results_arg in {"1", "true", "yes", "on"}
                status_started = time.perf_counter()
                if results_only:
                    status = get_results_status_cached()
                elif lite:
                    status = get_realtime_status_cached(include_monitor=include_monitor)
                else:
                    status = get_status_cached(include_logs=include_logs, include_monitor=include_monitor)
                status_ms = int((time.perf_counter() - status_started) * 1000)
                self._send(200, {"ok": True, "status": status})
                append_api_timing_log(
                    f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] api=status "
                    f"status_ms={status_ms} logs={int(include_logs)} monitor={int(include_monitor)} "
                    f"lite={int(lite)} results={int(results_only)} "
                    f"{brief_status_text(status)}"
                )
            elif parsed.path == "/api/events":
                query = parse_qs(parsed.query)
                logs_arg = query.get("logs", ["0"])[0].lower()
                include_logs = logs_arg not in {"0", "false", "no", "off"}
                monitor_arg = query.get("monitor", ["0"])[0].lower()
                include_monitor = monitor_arg in {"1", "true", "yes", "on"}
                lite_arg = query.get("lite", ["0"])[0].lower()
                lite = lite_arg in {"1", "true", "yes", "on"}
                results_arg = query.get("results", ["0"])[0].lower()
                results_only = results_arg in {"1", "true", "yes", "on"}
                try:
                    interval_sec = float(query.get("interval", ["1"])[0])
                except ValueError:
                    interval_sec = 1.0
                interval_sec = max(0.2, min(interval_sec, 10.0))
                self._send_events(
                    include_logs=include_logs,
                    include_monitor=include_monitor,
                    interval_sec=interval_sec,
                    lite=lite,
                    results_only=results_only,
                )
            elif parsed.path == "/api/config":
                self._send(200, {"ok": True, "env": read_env(), "target_config": read_target_config()})
            elif parsed.path.startswith("/api/alarm-artifacts/"):
                parts = [unquote(item) for item in parsed.path.split("/") if item]
                if len(parts) < 3 or parts[0:2] != ["api", "alarm-artifacts"]:
                    self._send(404, {"ok": False, "error": "artifact endpoint not found"})
                    return
                event_id = parts[2]
                try:
                    directory, manifest = load_alarm_artifact(event_id)
                except FileNotFoundError as exc:
                    self._send(404, {"ok": False, "error": str(exc)})
                    return
                except ValueError as exc:
                    self._send(400, {"ok": False, "error": str(exc)})
                    return
                if len(parts) == 3:
                    self._send(200, {"ok": True, "artifact": manifest})
                    return
                if len(parts) != 4:
                    self._send(404, {"ok": False, "error": "artifact endpoint not found"})
                    return
                action = parts[3]
                if action == "download":
                    file_name = str(manifest.get("iq_file", ""))
                    if not file_name or Path(file_name).name != file_name:
                        self._send(400, {"ok": False, "error": "invalid artifact IQ filename"})
                        return
                    iq_path = (directory / file_name).resolve()
                    if iq_path.parent != directory or not iq_path.is_file():
                        self._send(404, {"ok": False, "error": "artifact IQ file not found"})
                        return
                    self._send_file(iq_path, "application/octet-stream", iq_path.name)
                    return
                if action == "metadata":
                    file_name = str(manifest.get("metadata_file", ""))
                    if not file_name or Path(file_name).name != file_name:
                        self._send(404, {"ok": False, "error": "artifact metadata not found"})
                        return
                    metadata_path = (directory / file_name).resolve()
                    if metadata_path.parent != directory or not metadata_path.is_file():
                        self._send(404, {"ok": False, "error": "artifact metadata not found"})
                        return
                    self._send_file(metadata_path, "application/json; charset=utf-8", metadata_path.name)
                    return
                self._send(404, {"ok": False, "error": "artifact action not found"})
            elif parsed.path == "/api/log":
                query = parse_qs(parsed.query)
                kind = query.get("kind", ["pipeline"])[0]
                lines = int(query.get("lines", ["100"])[0])
                status = get_status()
                self._send(200, {"ok": True, "kind": kind, "text": status["logs"].get(kind, "")[-20000:] if lines else ""})
            else:
                self._send(404, {"ok": False, "error": "not found"})
        except Exception as exc:
            self._send(500, {"ok": False, "error": str(exc)})

    def do_POST(self) -> None:
        if not self._token_ok():
            self._send(401, {"ok": False, "error": "invalid token"})
            return
        parsed = urlparse(self.path)
        try:
            payload = self._json_body()
            if parsed.path == "/api/config":
                block_reason = config_change_block_reason()
                if block_reason:
                    self._send(409, {"ok": False, "error": f"config changes are blocked while {block_reason}"})
                    return
                env_updates = payload.get("env", {})
                target_config = payload.get("target_config", {})
                if isinstance(env_updates, dict):
                    write_env(env_updates)
                if isinstance(target_config, dict):
                    write_target_config(target_config)
                self._send(200, {"ok": True, "env": read_env(), "target_config": read_target_config()})
            elif parsed.path == "/api/start":
                self._send(202, {"ok": True, "result": run_script_async("start", "start_realtime_monitor.sh", timeout=240, create_run_id=True)})
            elif parsed.path == "/api/start-capture":
                self._send(200, {"ok": True, "result": run_script("start_capture_only.sh", timeout=60, child_run_id=get_current_run_id())})
            elif parsed.path == "/api/stop":
                self._send(200, {"ok": True, "result": run_script("stop_realtime_monitor.sh", timeout=90)})
            elif parsed.path == "/api/stop-capture":
                self._send(200, {"ok": True, "result": stop_one_process("capture")})
            elif parsed.path == "/api/clear-runtime":
                stop = run_script("stop_realtime_monitor.sh", timeout=90)
                clear = run_script("clear_runtime_data.sh", timeout=120)
                self._send(200, {"ok": True, "stop": stop, "clear": clear})
            elif parsed.path == "/api/restart":
                stop = run_script("stop_realtime_monitor.sh", timeout=90)
                run_id = generate_run_id()
                set_current_run_id(run_id)
                start = run_script("start_realtime_monitor.sh", timeout=240, child_run_id=run_id)
                self._send(200, {"ok": True, "stop": stop, "start": start})
            else:
                self._send(404, {"ok": False, "error": "not found"})
        except subprocess.TimeoutExpired as exc:
            self._send(504, {"ok": False, "error": f"command timeout: {exc}"})
        except Exception as exc:
            self._send(500, {"ok": False, "error": str(exc)})

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {self.address_string()} {fmt % args}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Orange Pi VHF monitor control server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--token", default=os.environ.get("VHF_CONTROL_TOKEN", ""))
    args = parser.parse_args()

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.control_token = args.token
    print(f"Orange Pi VHF control server listening: http://{args.host}:{args.port}/", flush=True)
    if args.token:
        print("Token auth: enabled", flush=True)
    else:
        print("Token auth: disabled", flush=True)
    httpd.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

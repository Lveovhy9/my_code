# -*- coding: utf-8 -*-
"""Simple Windows upper-computer GUI for the Orange Pi VHF monitor."""

from __future__ import annotations

import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any

from orangepi_api_client import DEFAULT_BASE_URL, OrangePiApiClient
from orangepi_control_urls import control_url_choices, default_control_url, normalize_control_url


def find_frequency_config_script() -> Path:
    root = Path(__file__).resolve().parent.parent
    preferred = root / "VHF框架" / "vhf_frequency_gui.py"
    if preferred.exists():
        return preferred
    matches = list(root.glob("VHF*/vhf_frequency_gui.py"))
    if matches:
        return matches[0]
    return preferred


FREQUENCY_CONFIG_SCRIPT = find_frequency_config_script()
FREQUENCY_CONFIG_DIR = FREQUENCY_CONFIG_SCRIPT.parent
LOCAL_TARGET_CONFIG_PATH = Path(__file__).resolve().parent / "rtl_iq_capture_windows" / "target_freqs_auto_group.json"
LOCAL_LOG_DIR = Path(__file__).resolve().parent / "logs"
REALTIME_PUSH_LOG_PATH = LOCAL_LOG_DIR / "realtime_push.log"
LOCAL_ALARM_ARTIFACT_DIR = Path(__file__).resolve().parent / "alarm_artifacts"
UNIVERSAL_ANALYZER_DIR = Path(__file__).resolve().parent.parent / "universal_iq_analyzer"
UNIVERSAL_ANALYZER_PYTHON = UNIVERSAL_ANALYZER_DIR / ".venv" / "Scripts" / "python.exe"
SPECTROGRAM_WORK_DIR = Path(__file__).resolve().parent.parent / "_alarm_spectrogram_worker_tmp"
ALARM_SPECTROGRAM_BANDWIDTH_HZ = 50_000.0
ALARM_SPECTROGRAM_FFT_SIZE = 1024
ALARM_RECORD_LIMIT = 120
ORANGEPI_PROJECT_DIR = "/home/orangepi/vhf_realtime_control_center_20260707"
ORANGEPI_USER = "orangepi"
ORANGEPI_PASSWORD = "orangepi"
WINSCP_EXE = Path("D:/WinSCP/WinSCP.com")


def now_text() -> str:
    return time.strftime("%H:%M:%S")


def now_text_ms() -> str:
    millis = int((time.time() % 1) * 1000)
    return time.strftime("%H:%M:%S") + f".{millis:03d}"


class UpperControl(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("VHF 香橙派监测控制")
        self.geometry("1100x740")
        self.minsize(920, 620)

        self.output: queue.Queue[object] = queue.Queue()
        self.busy = False
        self.refreshing = False
        self.config_dirty = False
        self.loading_config = False
        self.last_status: dict[str, Any] | None = None
        self.last_counts: dict[str, Any] = {}

        self.base_url_choices = control_url_choices()
        self.base_url_var = tk.StringVar(value=DEFAULT_BASE_URL)
        self.token_var = tk.StringVar(value="")
        self.state_var = tk.StringVar(value="未连接")
        self.summary_var = tk.StringVar(value="先点击 1. 连接/刷新")
        self.operation_var = tk.StringVar(value="空闲")
        self.push_var = tk.StringVar(value="实时推送：未连接")
        self.show_push_var = tk.BooleanVar(value=True)
        self.current_operation = ""
        self.operation_started = 0.0
        self.auto_refresh_job: str | None = None
        self.event_stream_running = False
        self.event_stream_connected = False
        self.event_stream_generation = 0
        self.event_stream_response_lock = threading.Lock()
        self.event_stream_response: Any | None = None
        self.event_stream_response_generation = -1
        self.artifact_poll_generation = 0
        self.artifact_poll_running = False
        self.push_count = 0
        self.last_push_time = 0.0
        self.push_watchdog_inflight = False
        self.last_status_remote_time = 0.0
        self.last_full_render_time = 0.0
        self.last_rendered_state = ""
        self.frequency_config_proc: subprocess.Popen | None = None
        self.artifact_lock = threading.Lock()
        self.artifact_queue: queue.Queue[str] = queue.Queue()
        self.artifact_worker_running = False
        self.artifact_download_inflight: set[str] = set()
        self.artifact_downloaded: set[str] = set()
        self.artifact_retry_after: dict[str, float] = {}
        self.spectrogram_worker_lock = threading.Lock()
        self.spectrogram_worker_proc: subprocess.Popen | None = None
        self.spectrogram_viewer_proc: subprocess.Popen | None = None
        self.realtime_log_queue: queue.Queue[str] = queue.Queue()
        self.realtime_log_worker_running = False

        self.group_start_var = tk.StringVar(value="118M")
        self.group_width_var = tk.StringVar(value="2M")
        self.sample_rate_var = tk.StringVar(value="2.048M")
        self.duration_var = tk.StringVar(value="5")
        self.interval_var = tk.StringVar(value="0")
        self.gain_var = tk.StringVar(value="30")

        self.fixed_energy_var = tk.BooleanVar(value=False)
        self.unknown_scan_var = tk.BooleanVar(value=False)
        self.yamnet_var = tk.BooleanVar(value=True)
        self.warmup_var = tk.BooleanVar(value=True)
        self.cross_iq_var = tk.BooleanVar(value=True)
        self.delete_no_signal_var = tk.BooleanVar(value=False)
        self.unknown_every_var = tk.StringVar(value="5")
        self.cross_window_var = tk.StringVar(value="5")
        self.cross_ratio_var = tk.StringVar(value="0.60")
        self.demod_workers_var = tk.StringVar(value="1")
        self.config_vars = [
            self.group_start_var,
            self.group_width_var,
            self.sample_rate_var,
            self.duration_var,
            self.interval_var,
            self.gain_var,
            self.fixed_energy_var,
            self.unknown_scan_var,
            self.yamnet_var,
            self.warmup_var,
            self.cross_iq_var,
            self.delete_no_signal_var,
            self.unknown_every_var,
            self.cross_window_var,
            self.cross_ratio_var,
            self.demod_workers_var,
        ]
        for var in self.config_vars:
            var.trace_add("write", self.on_config_var_changed)

        self.target_text: tk.Text
        self.summary_text: tk.Text
        self.log_text: tk.Text
        self.log_window_text: tk.Text | None = None
        self.log_window: tk.Toplevel | None = None
        self.advanced_window: tk.Toplevel | None = None
        self.alarm_window: tk.Toplevel | None = None
        self.alarm_window_tree: ttk.Treeview | None = None
        self.alarm_records_refresh_job: str | None = None
        self.status_tree: ttk.Treeview
        self.alarm_tree: ttk.Treeview
        self.bottom_tabs: ttk.Notebook
        self.alarm_tab: ttk.Frame
        self.alarm_nav_button: ttk.Button
        self.alarm_count_var = tk.StringVar(value="报警记录：0 条")
        self.push_label: ttk.Label
        self.start_button: ttk.Button
        self.pause_button: ttk.Button
        self.resume_button: ttk.Button
        self.stop_button: ttk.Button
        self.clear_button: ttk.Button
        self.save_button: ttk.Button

        self.configure_style()
        self.build()
        self.apply_disconnected_state()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(200, self.drain_output)
        self.after(1000, self.update_operation_clock)
        self.after(500, self.warmup_spectrogram_worker)
        self.after(500, self.restart_event_stream)
        self.start_realtime_log_writer()

    def configure_style(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        bg = "#f5f7fb"
        ink = "#14213d"
        self.configure(bg=bg)
        style.configure(".", font=("Microsoft YaHei UI", 10))
        style.configure("TFrame", background=bg)
        style.configure("Header.TFrame", background=ink)
        style.configure("Header.TLabel", background=ink, foreground="white", font=("Microsoft YaHei UI", 17, "bold"))
        style.configure("Hint.TLabel", background=bg, foreground="#475569", font=("Microsoft YaHei UI", 10))
        style.configure("Big.TButton", font=("Microsoft YaHei UI", 12, "bold"), padding=(16, 10))
        style.configure("Nav.TButton", font=("Microsoft YaHei UI", 10, "bold"), padding=(14, 8))
        style.configure("Sub.TLabel", background=bg, foreground=ink, font=("Microsoft YaHei UI", 12, "bold"))
        style.configure("State.TLabel", background=bg, foreground="#0f766e", font=("Microsoft YaHei UI", 13, "bold"))
        style.configure("Danger.TLabel", background=bg, foreground="#b91c1c", font=("Microsoft YaHei UI", 13, "bold"))
        style.configure("Treeview", rowheight=25, font=("Consolas", 9))

    def build(self) -> None:
        header = ttk.Frame(self, style="Header.TFrame", padding=(16, 12))
        header.pack(fill="x")
        ttk.Label(header, text="VHF 香橙派监测控制", style="Header.TLabel").pack(side="left")

        self.build_nav_bar()

        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(2, weight=1)

        self.build_top_bar(outer)
        self.build_main(outer)
        self.build_bottom(outer)

    def build_nav_bar(self) -> None:
        nav = ttk.Frame(self, padding=(12, 8, 12, 0))
        nav.pack(fill="x")
        ttk.Button(nav, text="监测控制", style="Nav.TButton", command=self.lift).pack(side="left", padx=(0, 8))
        ttk.Button(nav, text="频点配置", style="Nav.TButton", command=self.open_frequency_config).pack(side="left", padx=(0, 8))
        ttk.Button(nav, text="高级配置", style="Nav.TButton", command=self.open_advanced_window).pack(side="left", padx=(0, 8))
        ttk.Button(nav, text="运行日志", style="Nav.TButton", command=self.open_log_window).pack(side="left", padx=(0, 8))
        self.alarm_nav_button = ttk.Button(nav, text="报警记录 (0)", style="Nav.TButton", command=self.open_alarm_records)
        self.alarm_nav_button.pack(side="left", padx=(0, 8))

    def open_alarm_records(self) -> None:
        self.refresh_alarm_records()
        if self.alarm_window is not None and self.alarm_window.winfo_exists():
            self.alarm_window.lift()
            self.alarm_window.focus_force()
            return

        win = tk.Toplevel(self)
        self.alarm_window = win
        win.title("报警记录")
        win.geometry("920x560")
        win.minsize(720, 420)
        win.columnconfigure(0, weight=1)
        win.rowconfigure(1, weight=1)

        toolbar = ttk.Frame(win, padding=12)
        toolbar.grid(row=0, column=0, sticky="ew")
        ttk.Label(toolbar, textvariable=self.alarm_count_var, style="Sub.TLabel").pack(side="left")
        ttk.Button(toolbar, text="刷新", command=self.refresh_alarm_records).pack(side="right", padx=(8, 0))

        body = ttk.Frame(win, padding=(12, 0, 12, 12))
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        tree = self.create_alarm_tree(body)
        self.alarm_window_tree = tree
        tree.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.grid(row=0, column=1, sticky="ns")
        ttk.Button(
            body,
            text="查看详情",
            style="Big.TButton",
            command=lambda: self.open_selected_alarm_spectrogram(tree=tree),
        ).grid(row=1, column=0, columnspan=2, sticky="e", pady=(10, 0))
        tree.bind("<Double-1>", lambda event: self.open_selected_alarm_spectrogram(event, tree))
        win.protocol("WM_DELETE_WINDOW", self.close_alarm_window)
        self.refresh_alarm_records()
        win.lift()
        win.focus_force()

    def close_alarm_window(self) -> None:
        if self.alarm_window is not None and self.alarm_window.winfo_exists():
            self.alarm_window.destroy()
        self.alarm_window = None
        self.alarm_window_tree = None

    def schedule_alarm_records_refresh(self, delay_ms: int = 2500) -> None:
        if self.alarm_records_refresh_job is not None:
            try:
                self.after_cancel(self.alarm_records_refresh_job)
            except tk.TclError:
                pass
        self.alarm_records_refresh_job = self.after(delay_ms, self.run_scheduled_alarm_records_refresh)

    def run_scheduled_alarm_records_refresh(self) -> None:
        self.alarm_records_refresh_job = None
        self.refresh_alarm_records()

    def open_selected_alarm_spectrogram(self, _event=None, tree: ttk.Treeview | None = None) -> None:
        target_tree = tree or self.alarm_tree
        selection = target_tree.selection()
        if not selection:
            children = target_tree.get_children()
            if not children:
                messagebox.showinfo("暂无报警记录", "还没有收到报警记录。")
                return
            selection = (children[0],)
            target_tree.selection_set(selection[0])
        event_id = selection[0]
        npz_path = LOCAL_ALARM_ARTIFACT_DIR / event_id / "spectrogram.npz"
        if not npz_path.is_file():
            messagebox.showinfo("时频图未就绪", "该报警正在后台回传或生成时频图，请稍后刷新。")
            return
        self.open_alarm_spectrogram(npz_path)

    def open_alarm_spectrogram(self, npz_path: Path) -> None:
        if self.spectrogram_viewer_proc is not None and self.spectrogram_viewer_proc.poll() is None:
            self.spectrogram_viewer_proc.terminate()
        viewer = UNIVERSAL_ANALYZER_DIR / "alarm_spectrogram_viewer.py"
        python_exe = UNIVERSAL_ANALYZER_PYTHON if UNIVERSAL_ANALYZER_PYTHON.is_file() else Path(sys.executable)
        try:
            self.spectrogram_viewer_proc = subprocess.Popen(
                [str(python_exe), str(viewer), "--npz", str(npz_path)],
                cwd=str(UNIVERSAL_ANALYZER_DIR),
            )
        except Exception as exc:
            messagebox.showerror("打开失败", f"报警时频图启动失败：\n{exc}")

    def refresh_alarm_records(self) -> None:
        if not hasattr(self, "alarm_tree"):
            return
        started = time.perf_counter()
        records: list[tuple[float, str, str, str, str, str]] = []
        try:
            event_dirs = [
                path
                for path in LOCAL_ALARM_ARTIFACT_DIR.iterdir()
                if path.is_dir()
            ]
        except OSError:
            event_dirs = []
        event_dirs.sort(key=lambda path: path.stat().st_mtime if path.exists() else 0.0, reverse=True)
        total_dirs = len(event_dirs)
        scanned = 0
        for event_dir in event_dirs[:ALARM_RECORD_LIMIT]:
            manifest_path = event_dir / "manifest.json"
            if not (event_dir / "spectrogram.npz").is_file():
                continue
            try:
                scanned += 1
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                event_id = str(manifest.get("event_id") or event_dir.name)
                context = manifest.get("context", {})
                if not isinstance(context, dict):
                    context = {}
                epoch = float(context.get("event_time_epoch") or event_dir.stat().st_mtime)
                event_time = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch))
                if not context.get("event_time_epoch"):
                    created_at = str(manifest.get("created_at", ""))
                    if created_at:
                        event_time = datetime.fromisoformat(created_at).astimezone().strftime("%Y-%m-%d %H:%M:%S")
                channels = context.get("alarm_channels", [])
                if not isinstance(channels, list):
                    channels = []
                frequencies = []
                probabilities = []
                for channel in channels:
                    if not isinstance(channel, dict):
                        continue
                    try:
                        frequencies.append(f"{float(channel.get('frequency_hz')) / 1_000_000.0:.3f} MHz")
                    except (TypeError, ValueError):
                        pass
                    try:
                        probabilities.append(float(channel.get("max_prob")))
                    except (TypeError, ValueError):
                        pass
                frequency_text = ", ".join(frequencies) or "未知"
                probability_text = f"{max(probabilities):.2f}" if probabilities else "-"
                event_type = "测试" if context.get("test_only") else "报警"
                status = "时频图已就绪"
                records.append((epoch, event_id, event_time, frequency_text, probability_text, f"{event_type} / {status}"))
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue

        records.sort(key=lambda item: item[0], reverse=True)
        trees = [self.alarm_tree]
        if self.alarm_window_tree is not None and self.alarm_window_tree.winfo_exists():
            trees.append(self.alarm_window_tree)
        for tree in trees:
            tree.delete(*tree.get_children())
            for _epoch, event_id, event_time, frequency, probability, status in records:
                tree.insert("", "end", iid=event_id, values=(event_time, frequency, probability, status))
        count = len(records)
        suffix = f"最近 {count} / 本地 {total_dirs} 条" if total_dirs > ALARM_RECORD_LIMIT else f"{count} 条"
        self.alarm_count_var.set(f"报警记录：{suffix}")
        self.alarm_nav_button.configure(text=f"报警记录 ({count})")
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if elapsed_ms >= 50:
            self.append_realtime_push_log(
                f"[{now_text_ms()}] GUI 报警记录刷新耗时 {elapsed_ms} ms scanned={scanned} total_dirs={total_dirs}"
            )

    def create_alarm_tree(self, parent) -> ttk.Treeview:
        tree = ttk.Treeview(
            parent,
            columns=("time", "frequency", "probability", "status"),
            show="headings",
            selectmode="browse",
        )
        tree.heading("time", text="报警时间")
        tree.heading("frequency", text="频点")
        tree.heading("probability", text="最高概率")
        tree.heading("status", text="状态")
        tree.column("time", width=180, anchor="center")
        tree.column("frequency", width=180, anchor="center")
        tree.column("probability", width=100, anchor="center")
        tree.column("status", width=180, anchor="center")
        return tree

    def build_top_bar(self, parent: ttk.Frame) -> None:
        frame = ttk.LabelFrame(parent, text="连接", padding=10)
        frame.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text="香橙派地址").grid(row=0, column=0, sticky="w", padx=(0, 8))
        base_url_box = ttk.Combobox(
            frame,
            textvariable=self.base_url_var,
            values=self.base_url_choices,
            state="normal",
        )
        base_url_box.grid(row=0, column=1, sticky="ew", padx=(0, 8))
        ttk.Label(frame, text="Token").grid(row=0, column=2, sticky="w", padx=(0, 6))
        ttk.Entry(frame, textvariable=self.token_var, width=16, show="*").grid(row=0, column=3, sticky="ew", padx=(0, 8))
        ttk.Button(frame, text="启动香橙派服务", style="Big.TButton", command=self.start_orangepi_service).grid(row=0, column=4, padx=(0, 8))
        ttk.Button(frame, text="1. 连接/刷新", style="Big.TButton", command=self.refresh_status).grid(row=0, column=5)

        ttk.Label(frame, textvariable=self.state_var, style="State.TLabel").grid(row=1, column=0, columnspan=6, sticky="w", pady=(8, 0))
        ttk.Label(frame, textvariable=self.operation_var, style="Hint.TLabel").grid(row=2, column=0, columnspan=6, sticky="w", pady=(4, 0))
        ttk.Checkbutton(
            frame,
            text="显示实时推送",
            variable=self.show_push_var,
            command=self.toggle_push_visibility,
        ).grid(row=3, column=0, sticky="w", pady=(4, 0))
        self.push_label = ttk.Label(frame, textvariable=self.push_var, style="State.TLabel")
        self.push_label.grid(row=3, column=1, columnspan=5, sticky="w", pady=(4, 0))

    def build_main(self, parent: ttk.Frame) -> None:
        frame = ttk.Frame(parent)
        frame.grid(row=1, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)

        left = ttk.LabelFrame(frame, text="监测频点", padding=12)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left.columnconfigure(0, weight=1)
        ttk.Label(left, text="一行一个频点，例如 119.600M", style="Hint.TLabel").grid(row=0, column=0, sticky="w")
        self.target_text = tk.Text(left, height=9, font=("Consolas", 13), wrap="none")
        self.target_text.grid(row=1, column=0, sticky="nsew", pady=(8, 10))
        self.target_text.insert("1.0", "119.600M\n120.300M\n126.000M")
        self.target_text.edit_modified(False)
        self.target_text.bind("<<Modified>>", self.on_target_modified)
        self.save_button = ttk.Button(left, text="2. 保存频点和配置到香橙派", style="Big.TButton", command=self.save_remote_config)
        self.save_button.grid(row=2, column=0, sticky="ew")

        right = ttk.LabelFrame(frame, text="运行控制", padding=12)
        right.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        right.columnconfigure(0, weight=1)
        ttk.Label(right, textvariable=self.summary_var, style="State.TLabel", wraplength=460).grid(row=0, column=0, sticky="ew", pady=(0, 12))
        self.start_button = ttk.Button(right, text="3. 启动监测", style="Big.TButton", command=self.start_monitor)
        self.start_button.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        self.pause_button = ttk.Button(right, text="暂停采集，让处理追完", style="Big.TButton", command=self.stop_capture_only)
        self.pause_button.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        self.resume_button = ttk.Button(right, text="恢复采集，不重启模型", style="Big.TButton", command=self.start_capture_only)
        self.resume_button.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        self.stop_button = ttk.Button(right, text="全部停止", style="Big.TButton", command=self.stop_monitor)
        self.stop_button.grid(row=4, column=0, sticky="ew", pady=(0, 10))
        ttk.Button(right, text="打开大日志窗口", command=self.open_log_window).grid(row=5, column=0, sticky="ew", pady=(0, 10))
        ttk.Button(right, text="高级配置窗口", command=self.open_advanced_window).grid(row=6, column=0, sticky="ew", pady=(0, 10))
        self.clear_button = ttk.Button(right, text="清空历史，从零开始", command=self.clear_runtime_data)
        self.clear_button.grid(row=7, column=0, sticky="ew", pady=(0, 10))
        ttk.Label(
            right,
            text="推荐默认：YAMNet 开，启动预热开，跨 IQ 报警开，Unknown Scan 关。",
            style="Hint.TLabel",
            wraplength=460,
        ).grid(row=8, column=0, sticky="ew")

    def toggle_push_visibility(self) -> None:
        if self.show_push_var.get():
            self.push_label.grid(row=3, column=1, columnspan=5, sticky="w", pady=(4, 0))
        else:
            self.push_label.grid_remove()

    def append_realtime_push_log(self, line: str) -> None:
        self.realtime_log_queue.put(line.rstrip("\n") + "\n")

    def start_realtime_log_writer(self) -> None:
        if self.realtime_log_worker_running:
            return
        self.realtime_log_worker_running = True

        def worker() -> None:
            while self.realtime_log_worker_running:
                try:
                    line = self.realtime_log_queue.get(timeout=1.0)
                except queue.Empty:
                    continue
                try:
                    LOCAL_LOG_DIR.mkdir(parents=True, exist_ok=True)
                    with REALTIME_PUSH_LOG_PATH.open("a", encoding="utf-8") as file:
                        file.write(line)
                except OSError:
                    pass

        threading.Thread(target=worker, daemon=True).start()

    def build_push_snapshot(self, status: dict[str, Any], remote_time: float | None = None, now: float | None = None) -> dict[str, Any]:
        counts = status.get("counts", {})
        if isinstance(counts, dict) and counts:
            self.last_counts = dict(counts)
        has_counts = isinstance(counts, dict) and bool(counts)
        machine_state = status.get("machine_state", "UNKNOWN")
        capture_rows = counts.get("capture_rows", "--") if has_counts else "--"
        processed_iq = counts.get("processed_iq_files", "--") if has_counts else "--"
        pending_iq = counts.get("pending_iq_files", "--") if has_counts else "--"
        iq_files = counts.get("iq_files", "--") if has_counts else "--"
        part_files = counts.get("part_files", "--") if has_counts else "--"
        now_ts = time.time() if now is None else now
        gap_ms = None if not self.last_push_time else int(round((now_ts - self.last_push_time) * 1000))
        push_no = self.push_count + 1
        remote_text = "-"
        if isinstance(remote_time, (int, float)) and remote_time > 0:
            remote_text = time.strftime("%H:%M:%S", time.localtime(remote_time)) + f".{int((remote_time % 1) * 1000):03d}"
        return {
            "push_no": push_no,
            "now": now_ts,
            "gap_ms": gap_ms,
            "remote_text": remote_text,
            "machine_state": machine_state,
            "capture_rows": capture_rows,
            "processed_iq": processed_iq,
            "pending_iq": pending_iq,
            "iq_files": iq_files,
            "part_files": part_files,
            "has_counts": has_counts,
        }

    def build_advanced(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        fields = [
            ("起始频段", self.group_start_var),
            ("频段宽度", self.group_width_var),
            ("采样率", self.sample_rate_var),
            ("每频段秒数", self.duration_var),
            ("切换等待", self.interval_var),
            ("增益", self.gain_var),
            ("Unknown 每 N 段", self.unknown_every_var),
            ("跨 IQ 窗口", self.cross_window_var),
            ("报警比例", self.cross_ratio_var),
            ("解调并行数", self.demod_workers_var),
        ]
        for row, (label, var) in enumerate(fields):
            ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 8))
            ttk.Entry(parent, textvariable=var, width=14).grid(row=row, column=1, sticky="ew", pady=3)
        row = len(fields)
        ttk.Checkbutton(parent, text="固定能量预检", variable=self.fixed_energy_var).grid(row=row, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(parent, text="Unknown Scan", variable=self.unknown_scan_var).grid(row=row + 1, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(parent, text="YAMNet", variable=self.yamnet_var).grid(row=row + 2, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(parent, text="启动时预热模型", variable=self.warmup_var).grid(row=row + 3, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(parent, text="跨 IQ 报警", variable=self.cross_iq_var).grid(row=row + 4, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(parent, text="无信号删除 IQ", variable=self.delete_no_signal_var).grid(row=row + 5, column=0, columnspan=2, sticky="w")

    def build_bottom(self, parent: ttk.Frame) -> None:
        tabs = ttk.Notebook(parent)
        self.bottom_tabs = tabs
        tabs.grid(row=2, column=0, sticky="nsew", pady=(12, 0))

        status_tab = ttk.Frame(tabs, padding=10)
        event_tab = ttk.Frame(tabs, padding=10)
        self.alarm_tab = event_tab
        summary_tab = ttk.Frame(tabs, padding=10)
        log_tab = ttk.Frame(tabs, padding=10)
        tabs.add(status_tab, text="状态")
        tabs.add(event_tab, text="报警记录")
        tabs.add(summary_tab, text="运行摘要")
        tabs.add(log_tab, text="原始日志")

        status_tab.columnconfigure(0, weight=1)
        status_tab.rowconfigure(0, weight=1)
        self.status_tree = ttk.Treeview(status_tab, columns=("key", "value"), show="headings")
        self.status_tree.heading("key", text="项目")
        self.status_tree.heading("value", text="值")
        self.status_tree.column("key", width=180, anchor="w")
        self.status_tree.column("value", width=600, anchor="w")
        self.status_tree.grid(row=0, column=0, sticky="nsew")

        event_tab.columnconfigure(0, weight=1)
        event_tab.rowconfigure(1, weight=1)
        alarm_toolbar = ttk.Frame(event_tab)
        alarm_toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(alarm_toolbar, textvariable=self.alarm_count_var, style="Sub.TLabel").pack(side="left")
        ttk.Button(alarm_toolbar, text="刷新", command=self.refresh_alarm_records).pack(side="right", padx=(8, 0))
        ttk.Button(alarm_toolbar, text="查看详情", command=self.open_selected_alarm_spectrogram).pack(side="right")

        alarm_list = ttk.Frame(event_tab)
        alarm_list.grid(row=1, column=0, sticky="nsew")
        alarm_list.columnconfigure(0, weight=1)
        alarm_list.rowconfigure(0, weight=1)
        self.alarm_tree = ttk.Treeview(
            alarm_list,
            columns=("time", "frequency", "probability", "status"),
            show="headings",
            selectmode="browse",
        )
        self.alarm_tree.heading("time", text="报警时间")
        self.alarm_tree.heading("frequency", text="频点")
        self.alarm_tree.heading("probability", text="最高概率")
        self.alarm_tree.heading("status", text="状态")
        self.alarm_tree.column("time", width=180, anchor="center")
        self.alarm_tree.column("frequency", width=180, anchor="center")
        self.alarm_tree.column("probability", width=100, anchor="center")
        self.alarm_tree.column("status", width=180, anchor="center")
        alarm_scroll = ttk.Scrollbar(alarm_list, orient="vertical", command=self.alarm_tree.yview)
        self.alarm_tree.configure(yscrollcommand=alarm_scroll.set)
        self.alarm_tree.grid(row=0, column=0, sticky="nsew")
        alarm_scroll.grid(row=0, column=1, sticky="ns")
        self.alarm_tree.bind("<Double-1>", self.open_selected_alarm_spectrogram)
        self.refresh_alarm_records()

        summary_tab.columnconfigure(0, weight=1)
        summary_tab.rowconfigure(0, weight=1)
        self.summary_text = tk.Text(summary_tab, font=("Microsoft YaHei UI", 11), wrap="word")
        self.summary_text.grid(row=0, column=0, sticky="nsew")

        log_tab.columnconfigure(0, weight=1)
        log_tab.rowconfigure(0, weight=1)
        self.log_text = tk.Text(log_tab, font=("Consolas", 9), wrap="word")
        self.log_text.grid(row=0, column=0, sticky="nsew")

    def open_advanced_window(self) -> None:
        if self.advanced_window is not None and self.advanced_window.winfo_exists():
            self.advanced_window.lift()
            return

        win = tk.Toplevel(self)
        self.advanced_window = win
        win.title("高级配置")
        win.geometry("430x560")
        win.minsize(360, 420)
        win.columnconfigure(0, weight=1)
        win.rowconfigure(0, weight=1)

        canvas = tk.Canvas(win, highlightthickness=0)
        scrollbar = ttk.Scrollbar(win, orient="vertical", command=canvas.yview)
        body = ttk.Frame(canvas, padding=14)
        body.columnconfigure(0, weight=1)
        canvas.create_window((0, 0), window=body, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        body.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        ttk.Label(body, text="高级配置", style="Sub.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 10))
        form = ttk.Frame(body)
        form.grid(row=1, column=0, sticky="ew")
        form.columnconfigure(1, weight=1)
        self.build_advanced(form)
        ttk.Button(body, text="保存配置到香橙派", style="Big.TButton", command=self.save_remote_config).grid(row=2, column=0, sticky="ew", pady=(16, 0))

    def open_log_window(self) -> None:
        if self.log_window is not None and self.log_window.winfo_exists():
            self.log_window.lift()
            return

        win = tk.Toplevel(self)
        self.log_window = win
        win.title("杩愯鏃ュ織")
        win.geometry("1050x720")
        win.minsize(760, 480)
        win.columnconfigure(0, weight=1)
        win.rowconfigure(1, weight=1)
        top = ttk.Frame(win, padding=10)
        top.grid(row=0, column=0, sticky="ew")
        ttk.Label(top, text="澶ф棩蹇楃獥鍙ｏ細鑷姩璺熼殢鍒锋柊锛屼篃鍙互鎵嬪姩鍒锋柊", style="Hint.TLabel").pack(side="left")
        ttk.Button(top, text="绔嬪嵆鍒锋柊", command=self.refresh_logs).pack(side="right")
        text = tk.Text(win, font=("Consolas", 10), wrap="none")
        text.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        self.log_window_text = text
        if self.last_status:
            self.update_text_views(self.last_status)

    def on_target_modified(self, _event=None) -> None:
        if self.loading_config:
            self.target_text.edit_modified(False)
            return
        if self.target_text.edit_modified():
            self.config_dirty = True
            self.summary_var.set("频点已修改，还没有保存到香橙派。点“保存频点和配置到香橙派”。")
            self.target_text.edit_modified(False)

    def client(self) -> OrangePiApiClient:
        return OrangePiApiClient(self.selected_base_url(), self.token_var.get().strip())

    def on_config_var_changed(self, *_args: object) -> None:
        if self.loading_config:
            return
        self.config_dirty = True
        self.summary_var.set("配置已修改，还没有保存到香橙派。点“保存频点和配置到香橙派”。")

    @staticmethod
    def parse_frequency_mhz(text: str) -> float:
        value = text.strip().lower().replace("_", "").replace(",", "")
        multiplier = 1.0
        if value.endswith("mhz"):
            value = value[:-3]
        elif value.endswith("m"):
            value = value[:-1]
        elif value.endswith("khz"):
            value = value[:-3]
            multiplier = 1 / 1000.0
        elif value.endswith("k"):
            value = value[:-1]
            multiplier = 1 / 1000.0
        elif value.endswith("hz"):
            value = value[:-2]
            multiplier = 1 / 1_000_000.0
        return round(float(value) * multiplier, 3)

    def sync_local_frequency_config_files(self, targets: list[str], target_config: dict[str, Any]) -> None:
        def normalize_points(raw_points: Any) -> list[float]:
            if isinstance(raw_points, str):
                raw_points = [item.strip() for item in raw_points.replace("\n", ",").split(",") if item.strip()]
            if not isinstance(raw_points, list):
                return []
            values: list[float] = []
            seen: set[float] = set()
            for item in raw_points:
                value = item.get("frequency", item.get("value", item.get("mhz"))) if isinstance(item, dict) else item
                try:
                    freq = round(self.parse_frequency_mhz(value), 3)
                except Exception:
                    continue
                if freq not in seen:
                    seen.add(freq)
                    values.append(freq)
            return values

        bands = target_config.get("bands")
        if isinstance(bands, list) and bands:
            FREQUENCY_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            normalized_bands = []
            partitions = []
            manual_freqs: list[float] = []
            seen_manual: set[float] = set()
            for index, band in enumerate(bands, start=1):
                if not isinstance(band, dict):
                    continue
                start_freq = round(self.parse_frequency_mhz(band.get("start_freq", band.get("start", 0))), 3)
                end_freq = round(self.parse_frequency_mhz(band.get("end_freq", band.get("end", 0))), 3)
                if end_freq <= start_freq:
                    continue
                mode = str(band.get("mode", "manual")).strip().lower() or "manual"
                points = normalize_points(band.get("monitor_points", band.get("points", band.get("target_freqs", []))))
                if mode == "manual":
                    for freq in points:
                        if freq not in seen_manual:
                            seen_manual.add(freq)
                            manual_freqs.append(freq)
                band_points = [{"frequency": freq, "enabled": True} for freq in points]
                normalized_band = {
                    "partition": index,
                    "name": str(band.get("name", f"Band {index}")),
                    "range": f"{start_freq:.3f}-{end_freq:.3f}",
                    "start_freq": start_freq,
                    "end_freq": end_freq,
                    "mode": mode,
                    "monitor_points": band_points,
                    "total_time": float(band.get("total_time", 5) or 5),
                    "sample_time": float(band.get("sample_time", 1) or 1),
                    "interval": float(band.get("interval", 0) or 0),
                    "status": str(band.get("status", "configured") or "configured"),
                }
                normalized_bands.append(normalized_band)
                partitions.append({
                    "partition": index,
                    "name": normalized_band["name"],
                    "range": normalized_band["range"],
                    "start_freq": start_freq,
                    "end_freq": end_freq,
                    "mode": mode,
                    "status": normalized_band["status"],
                    "points": band_points,
                    "total_time": normalized_band["total_time"],
                    "sample_time": normalized_band["sample_time"],
                })
            (FREQUENCY_CONFIG_DIR / "monitor_points.json").write_text(
                json.dumps(
                    {
                        "bands": normalized_bands,
                        "partitions": partitions,
                        "target_freqs": [f"{freq:.3f}M" for freq in manual_freqs],
                    },
                    ensure_ascii=False,
                    indent=2,
                ) + "\n",
                encoding="utf-8",
            )
            (FREQUENCY_CONFIG_DIR / "monitor_points.txt").write_text(
                "\n".join(f"{freq:.3f}" for freq in manual_freqs) + ("\n" if manual_freqs else ""),
                encoding="utf-8",
            )

            local_target = dict(target_config)
            local_target["bands"] = normalized_bands
            local_target["target_freqs"] = [f"{freq:.3f}M" for freq in manual_freqs]
            LOCAL_TARGET_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            LOCAL_TARGET_CONFIG_PATH.write_text(
                json.dumps(local_target, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return

        freqs = sorted({
            self.parse_frequency_mhz(item)
            for item in targets
            if str(item).strip()
        })
        FREQUENCY_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        partitions = []
        for start in range(118, 136, 2):
            end = start + 2
            points = [
                {"frequency": freq, "enabled": True}
                for freq in freqs
                if start <= freq < end
            ]
            if points:
                partitions.append({
                    "range": f"{start}-{end}",
                    "status": "configured",
                    "points": points,
                })
        (FREQUENCY_CONFIG_DIR / "monitor_points.json").write_text(
            json.dumps({"partitions": partitions}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        (FREQUENCY_CONFIG_DIR / "monitor_points.txt").write_text(
            "\n".join(f"{freq:.3f}" for freq in freqs) + ("\n" if freqs else ""),
            encoding="utf-8",
        )

        local_target = dict(target_config)
        local_target["target_freqs"] = [f"{freq:.3f}M" for freq in freqs]
        LOCAL_TARGET_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        LOCAL_TARGET_CONFIG_PATH.write_text(
            json.dumps(local_target, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def open_frequency_config(self) -> None:
        if self.frequency_config_proc is not None and self.frequency_config_proc.poll() is None:
            messagebox.showinfo("频点配置已打开", "频点配置窗口已经在运行。")
            return
        if not FREQUENCY_CONFIG_SCRIPT.exists():
            messagebox.showerror("找不到频点配置界面", f"未找到：\n{FREQUENCY_CONFIG_SCRIPT}")
            return
        try:
            env = os.environ.copy()
            env["VHF_CONTROL_URL"] = self.selected_base_url()
            env["VHF_CONTROL_TOKEN"] = self.token_var.get().strip()
            self.frequency_config_proc = subprocess.Popen(
                [sys.executable, str(FREQUENCY_CONFIG_SCRIPT)],
                cwd=str(FREQUENCY_CONFIG_SCRIPT.parent),
                env=env,
            )
        except Exception as exc:
            messagebox.showerror("打开失败", f"频点配置界面启动失败：\n{exc}")

    def restart_event_stream(self) -> None:
        self.event_stream_generation += 1
        self.event_stream_running = False
        self.event_stream_connected = False
        self.close_event_stream_response()
        self.start_event_stream()

    def set_event_stream_response(self, generation: int, response: Any | None) -> None:
        with self.event_stream_response_lock:
            if response is None:
                if self.event_stream_response_generation == generation:
                    self.event_stream_response = None
                    self.event_stream_response_generation = -1
                return
            self.event_stream_response = response
            self.event_stream_response_generation = generation

    def close_event_stream_response(self) -> None:
        with self.event_stream_response_lock:
            response = self.event_stream_response
            self.event_stream_response = None
            self.event_stream_response_generation = -1
        if response is not None:
            try:
                response.close()
            except Exception:
                pass

    def start_event_stream(self) -> None:
        if self.event_stream_running:
            return
        self.event_stream_running = True
        generation = self.event_stream_generation
        client = self.client()

        def worker() -> None:
            connected_notified = False
            last_worker_received_at = 0.0
            while generation == self.event_stream_generation:
                try:
                    def handle_event(event: dict[str, Any]) -> None:
                        nonlocal connected_notified, last_worker_received_at
                        if generation != self.event_stream_generation:
                            return
                        if not connected_notified:
                            self.output.put(("SSE_CONNECTED", generation))
                            connected_notified = True
                        status = event.get("status") if isinstance(event, dict) else None
                        if not isinstance(status, dict):
                            return
                        worker_received_at = time.time()
                        worker_gap_ms = (
                            None
                            if not last_worker_received_at
                            else int((worker_received_at - last_worker_received_at) * 1000)
                        )
                        last_worker_received_at = worker_received_at
                        self.output.put((
                            "STATUS_PUSH",
                            status,
                            event.get("time") if isinstance(event, dict) else None,
                            worker_received_at,
                            worker_gap_ms,
                        ))

                    client.stream_events(
                        on_event=handle_event,
                        interval_sec=0.75,
                        lite=True,
                        on_open=lambda response, gen=generation: self.set_event_stream_response(gen, response),
                        stop_check=lambda gen=generation: gen != self.event_stream_generation,
                    )
                except Exception as exc:
                    connected_notified = False
                    if generation == self.event_stream_generation:
                        self.output.put(("SSE_DISCONNECTED", str(exc)))
                    time.sleep(2)
                else:
                    connected_notified = False
                    if generation == self.event_stream_generation:
                        self.output.put(("SSE_DISCONNECTED", "event stream ended"))
                    time.sleep(1)

        threading.Thread(target=worker, daemon=True).start()

    def start_artifact_poll(self) -> None:
        if self.artifact_poll_running:
            return
        self.artifact_poll_running = True
        self.artifact_poll_generation += 1
        generation = self.artifact_poll_generation

        def worker() -> None:
            while generation == self.artifact_poll_generation:
                try:
                    payload = self.client().call("/api/status?logs=0", timeout=15)
                    status = payload.get("status", {}) if isinstance(payload, dict) else {}
                    if isinstance(status, dict):
                        self.maybe_schedule_alarm_artifact(status)
                except Exception as exc:
                    self.append_realtime_push_log(f"[{now_text_ms()}] 报警 artifact 轮询失败：{exc}")
                    time.sleep(5.0)
                    continue
                time.sleep(5.0)

        threading.Thread(target=worker, daemon=True).start()

    def maybe_schedule_alarm_artifact(self, status: dict[str, Any]) -> None:
        info = status.get("latest_alarm_artifact")
        if not isinstance(info, dict) or not info.get("ready"):
            return
        event_id = str(info.get("event_id", "")).strip()
        if not event_id or Path(event_id).name != event_id:
            return
        local_event_dir = LOCAL_ALARM_ARTIFACT_DIR / event_id
        local_manifest = local_event_dir / "manifest.json"
        local_spectrogram = local_event_dir / "spectrogram.npz"
        now = time.time()
        with self.artifact_lock:
            if event_id in self.artifact_downloaded or event_id in self.artifact_download_inflight:
                return
            if now < self.artifact_retry_after.get(event_id, 0.0):
                return
            if local_manifest.is_file() and local_spectrogram.is_file():
                self.artifact_downloaded.add(event_id)
                return
            self.artifact_download_inflight.add(event_id)
            if not self.artifact_worker_running:
                self.artifact_worker_running = True
                threading.Thread(target=self.artifact_worker_loop, daemon=True).start()
        self.artifact_queue.put(event_id)
        self.append_realtime_push_log(f"[{now_text_ms()}] 报警 IQ 已加入后台队列：{event_id}")

    def artifact_worker_loop(self) -> None:
        while True:
            try:
                event_id = self.artifact_queue.get(timeout=10.0)
            except queue.Empty:
                with self.artifact_lock:
                    if self.artifact_queue.empty():
                        self.artifact_worker_running = False
                        return
                    continue
            try:
                self.download_alarm_artifact(self.client(), event_id)
            finally:
                self.artifact_queue.task_done()

    @staticmethod
    def file_sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def download_alarm_artifact(self, client: OrangePiApiClient, event_id: str) -> None:
        event_dir = LOCAL_ALARM_ARTIFACT_DIR / event_id
        try:
            response = client.call(f"/api/alarm-artifacts/{event_id}", timeout=15)
            manifest = response.get("artifact", {}) if isinstance(response, dict) else {}
            iq_name = str(manifest.get("iq_file", ""))
            if not iq_name or Path(iq_name).name != iq_name:
                raise RuntimeError("报警 IQ 文件名无效")
            event_dir.mkdir(parents=True, exist_ok=True)
            iq_path = event_dir / iq_name
            iq_part = event_dir / (iq_name + ".part")
            bytes_written = client.download(
                f"/api/alarm-artifacts/{event_id}/download",
                iq_part,
            )
            expected_size = int(manifest.get("iq_size_bytes", 0) or 0)
            if expected_size and bytes_written != expected_size:
                raise RuntimeError(f"IQ 大小不一致：{bytes_written} != {expected_size}")
            expected_sha256 = str(manifest.get("iq_sha256", ""))
            if expected_sha256 and self.file_sha256(iq_part) != expected_sha256:
                raise RuntimeError("IQ SHA256 校验失败")
            iq_part.replace(iq_path)

            metadata_name = str(manifest.get("metadata_file", ""))
            if metadata_name and Path(metadata_name).name == metadata_name:
                metadata_part = event_dir / (metadata_name + ".part")
                client.download(
                    f"/api/alarm-artifacts/{event_id}/metadata",
                    metadata_part,
                )
                metadata_part.replace(event_dir / metadata_name)

            (event_dir / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            metadata_path = event_dir / metadata_name if metadata_name else None
            if metadata_path is None or not metadata_path.is_file():
                raise RuntimeError("报警元数据 JSON 未下载")
            self.output.put(("ARTIFACT_STATUS", f"IQ 已回传，正在生成时频数据：{event_id}"))
            self.process_alarm_spectrogram(event_dir, iq_path, metadata_path)
            with self.artifact_lock:
                self.artifact_downloaded.add(event_id)
                self.artifact_retry_after.pop(event_id, None)
            self.output.put(("ARTIFACT_READY", f"报警 IQ 和时频数据已就绪：{event_id}，{bytes_written} 字节"))
        except Exception as exc:
            with self.artifact_lock:
                self.artifact_retry_after[event_id] = time.time() + 10.0
            self.output.put(("ARTIFACT_STATUS", f"报警 IQ 回传失败：{event_id}，{exc}"))
        finally:
            with self.artifact_lock:
                self.artifact_download_inflight.discard(event_id)

    def process_alarm_spectrogram(self, event_dir: Path, iq_path: Path, metadata_path: Path) -> None:
        worker = UNIVERSAL_ANALYZER_DIR / "alarm_spectrogram_worker.py"
        if not worker.is_file():
            raise RuntimeError(f"找不到时频图处理器：{worker}")
        python_exe = UNIVERSAL_ANALYZER_PYTHON if UNIVERSAL_ANALYZER_PYTHON.is_file() else Path(sys.executable)
        building = event_dir / "spectrogram.building.npz"
        output = event_dir / "spectrogram.npz"
        work_dir = SPECTROGRAM_WORK_DIR / event_dir.name
        work_iq = work_dir / iq_path.name
        work_metadata = work_dir / metadata_path.name
        work_output = work_dir / "spectrogram.npz"
        target_frequency_hz = 0.0
        manifest_path = event_dir / "manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            context = manifest.get("context", {})
            channels = context.get("alarm_channels", []) if isinstance(context, dict) else []
            if isinstance(channels, list) and channels and isinstance(channels[0], dict):
                target_frequency_hz = float(channels[0].get("frequency_hz", 0.0) or 0.0)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            target_frequency_hz = 0.0
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            try:
                work_iq.unlink()
            except FileNotFoundError:
                pass
            try:
                work_iq.hardlink_to(iq_path)
            except (AttributeError, OSError):
                shutil.copy2(iq_path, work_iq)
            shutil.copy2(metadata_path, work_metadata)
            try:
                work_output.unlink()
            except FileNotFoundError:
                pass
        except Exception:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise
        try:
            building.unlink()
        except FileNotFoundError:
            pass
        try:
            with self.spectrogram_worker_lock:
                proc = self.ensure_spectrogram_worker_locked(python_exe, worker)
                if proc.stdin is None or proc.stdout is None:
                    raise RuntimeError("时频图常驻处理器管道不可用")
                proc.stdin.write(json.dumps({
                    "iq": str(work_iq),
                    "metadata": str(work_metadata),
                    "output": str(work_output),
                    "target_frequency_hz": target_frequency_hz,
                    "display_bandwidth_hz": ALARM_SPECTROGRAM_BANDWIDTH_HZ,
                    "processing_mode": "narrow",
                    "narrow_sample_rate_hz": 128_000.0,
                    "narrow_fft_size": ALARM_SPECTROGRAM_FFT_SIZE,
                }, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    raise RuntimeError("时频图常驻处理器提前退出")
                result = json.loads(line)
            if not result.get("ok"):
                raise RuntimeError(str(result.get("error", "时频图处理失败")))
            if not work_output.is_file():
                raise RuntimeError("时频图处理器没有生成结果文件")
            shutil.copy2(work_output, building)
            building.replace(output)
            work_meta = work_dir / "spectrogram_meta.json"
            if work_meta.is_file():
                shutil.copy2(work_meta, event_dir / "spectrogram_meta.json")
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def ensure_spectrogram_worker_locked(self, python_exe: Path, worker: Path) -> subprocess.Popen:
        proc = self.spectrogram_worker_proc
        if proc is not None and proc.poll() is None:
            return proc
        self.spectrogram_worker_proc = subprocess.Popen(
            [str(python_exe), str(worker), "--server"],
            cwd=str(UNIVERSAL_ANALYZER_DIR),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        return self.spectrogram_worker_proc

    def warmup_spectrogram_worker(self) -> None:
        worker = UNIVERSAL_ANALYZER_DIR / "alarm_spectrogram_worker.py"
        if not worker.is_file():
            return
        python_exe = UNIVERSAL_ANALYZER_PYTHON if UNIVERSAL_ANALYZER_PYTHON.is_file() else Path(sys.executable)
        threading.Thread(
            target=lambda: self.ensure_spectrogram_worker_background(python_exe, worker),
            daemon=True,
        ).start()

    def ensure_spectrogram_worker_background(self, python_exe: Path, worker: Path) -> None:
        try:
            with self.spectrogram_worker_lock:
                self.ensure_spectrogram_worker_locked(python_exe, worker)
        except Exception as exc:
            self.output.put(("ARTIFACT_STATUS", f"时频图处理器预热失败：{exc}"))

    def on_close(self) -> None:
        self.event_stream_generation += 1
        self.event_stream_running = False
        self.realtime_log_worker_running = False
        self.close_event_stream_response()
        with self.spectrogram_worker_lock:
            proc = self.spectrogram_worker_proc
            self.spectrogram_worker_proc = None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.destroy()

    def run_bg(self, label: str, func, blocking: bool = True) -> None:
        if blocking and self.busy:
            messagebox.showinfo("正在执行", "已有操作正在执行，请稍等。")
            return
        if not blocking and self.refreshing:
            return
        if blocking:
            self.busy = True
            self.current_operation = label
            self.operation_started = time.time()
            self.operation_var.set(self.operation_message(label, 0))
        else:
            self.refreshing = True
        self.state_var.set(f"{label}...")

        def worker() -> None:
            started = time.time()
            try:
                result = func()
                elapsed_ms = int((time.time() - started) * 1000)
                if label == "刷新状态":
                    self.output.put(("REFRESH_DONE", elapsed_ms))
                self.output.put(("MESSAGE", f"[{now_text()}] {label} 完成\n"))
                if isinstance(result, dict) and "status" in result:
                    self.output.put(("STATUS", result["status"]))
                elif isinstance(result, dict) and "env" in result and "target_config" in result:
                    self.output.put(("CONFIG", result, label))
            except Exception as exc:
                self.output.put(("MESSAGE", f"[{now_text()}] {label} 失败：{exc}\n"))
            finally:
                if blocking:
                    self.busy = False
                    self.current_operation = ""
                    self.operation_started = 0.0
                    self.output.put(("OPERATION", "空闲"))
                else:
                    self.refreshing = False

        threading.Thread(target=worker, daemon=True).start()

    def orange_pi_host(self) -> str:
        text = self.selected_base_url()
        if "://" in text:
            text = text.split("://", 1)[1]
        return text.split("/", 1)[0].split(":", 1)[0].strip()

    def selected_base_url(self) -> str:
        text = normalize_control_url(self.base_url_var.get())
        return text or default_control_url()

    def start_orangepi_service(self) -> None:
        def work() -> dict[str, Any]:
            host = self.orange_pi_host()
            if not host:
                raise RuntimeError("香橙派地址为空")
            if not WINSCP_EXE.exists():
                raise RuntimeError(f"找不到 WinSCP: {WINSCP_EXE}")
            open_url = f"sftp://{ORANGEPI_USER}:{ORANGEPI_PASSWORD}@{host}/"
            proc = subprocess.run(
                [
                    str(WINSCP_EXE),
                    "/timeout=20",
                    "/ini=nul",
                    "/command",
                    f"open {open_url} -hostkey=*",
                    f"call cd {ORANGEPI_PROJECT_DIR} && scripts/start_control_server.sh && scripts/status_control_server.sh",
                    "exit",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            if proc.returncode != 0:
                raise RuntimeError(proc.stdout.strip() or f"WinSCP returncode={proc.returncode}")
            time.sleep(1.0)
            return self.client().call("/api/status?logs=0", timeout=10)

        self.run_bg("启动香橙派服务", work)

    def refresh_status(self) -> None:
        self.run_bg("刷新状态", lambda: self.client().call("/api/status?logs=0", timeout=10), blocking=False)

    def refresh_logs(self) -> None:
        self.run_bg("刷新日志", lambda: self.client().call("/api/status", timeout=30), blocking=False)

    @staticmethod
    def operation_message(label: str, elapsed: int) -> str:
        hints = {
            "启动监测": "正在启动：会加载并预热 YAMNet，通常需要几十秒。",
            "恢复采集": "正在恢复采集：只启动 RTL-SDR，不重启 YAMNet。",
            "暂停采集": "正在暂停采集：pipeline/YAMNet 会继续保持运行。",
            "停止监测": "正在停止所有进程。",
            "清空历史": "正在停止进程并清空 IQ/WAV/CSV/日志。",
            "保存配置": "正在把频点和配置写入香橙派。",
            "启动香橙派服务": "正在通过 SSH/SFTP 启动 8787 控制服务。",
        }
        hint = hints.get(label, f"正在执行：{label}")
        return f"{hint} 已等待 {elapsed} 秒。"

    def update_operation_clock(self) -> None:
        if self.busy and self.current_operation and self.operation_started:
            elapsed = int(time.time() - self.operation_started)
            self.operation_var.set(self.operation_message(self.current_operation, elapsed))
        self.after(1000, self.update_operation_clock)

    def save_remote_config(self) -> None:
        status_for_check = self.last_status
        try:
            fresh = self.client().call("/api/status?logs=0", timeout=8)
            if isinstance(fresh, dict) and isinstance(fresh.get("status"), dict):
                status_for_check = fresh["status"]
                self.last_status = status_for_check
        except Exception:
            pass
        if status_for_check:
            state, _description, action = self.compute_state(status_for_check)
            if state not in {"STOPPED", "PAUSED_CAPTURE"}:
                messagebox.showwarning(
                    "运行中不能保存频点",
                    f"当前状态：{state}\n\n请先暂停采集或全部停止，再保存频点配置。\n\n{action}",
                )
                return
        targets = [line.strip() for line in self.target_text.get("1.0", "end").splitlines() if line.strip()]
        if not targets:
            messagebox.showwarning("缺少频点", "请至少填写一个监测频点。")
            return
        payload = {
            "target_config": {
                "group_start": self.group_start_var.get().strip(),
                "group_width": self.group_width_var.get().strip(),
                "sample_rate": self.sample_rate_var.get().strip(),
                "duration": float(self.duration_var.get().strip() or "5"),
                "interval": float(self.interval_var.get().strip() or "0"),
                "gain": self.gain_var.get().strip(),
                "tuner_bandwidth": "0",
                "target_freqs": targets,
            },
            "env": {
                "USE_CAPTURE_PLAN": "1",
                "FIXED_CHANNELS": "auto",
                "FIXED_ENERGY_CHECK": "1" if self.fixed_energy_var.get() else "0",
                "ENABLE_UNKNOWN_SCAN": "1" if self.unknown_scan_var.get() else "0",
                "UNKNOWN_SCAN_EVERY_N_FILES": self.unknown_every_var.get().strip() or "5",
                "ENABLE_YAMNET": "1" if self.yamnet_var.get() else "0",
                "DEMOD_WORKERS": self.demod_workers_var.get().strip() or "1",
                "WARMUP_YAMNET_ON_START": "1" if self.warmup_var.get() else "0",
                "WARMUP_PIPELINE_ON_START": "1" if self.warmup_var.get() else "0",
                "ENABLE_CROSS_IQ_ALARM": "1" if self.cross_iq_var.get() else "0",
                "CROSS_IQ_WINDOW_FILES": self.cross_window_var.get().strip() or "5",
                "CROSS_IQ_BAD_RATIO": self.cross_ratio_var.get().strip() or "0.60",
                "DELETE_NO_SIGNAL": "1" if self.delete_no_signal_var.get() else "0",
            },
        }
        def work() -> dict[str, Any]:
            result = self.client().call("/api/config", method="POST", data=payload, timeout=30)
            target_config = result.get("target_config", payload["target_config"])
            self.sync_local_frequency_config_files(targets, target_config)
            return result

        self.summary_var.set("正在保存频点和配置到香橙派...")
        self.run_bg("保存配置", work)

    def start_monitor(self) -> None:
        if self.last_status:
            state, _description, action = self.compute_state(self.last_status)
            if state == "ERROR_DISK_FULL":
                messagebox.showwarning("磁盘空间不足", action)
                return
            if state != "STOPPED":
                messagebox.showinfo("当前不能启动", f"当前状态：{state}\n{action}")
                return
            processes = self.last_status.get("processes", {})
            pipeline_running = bool(processes.get("pipeline", {}).get("running"))
            capture_running = bool(processes.get("capture", {}).get("running"))
            if pipeline_running and not capture_running:
                messagebox.showinfo("请用恢复采集", "pipeline/YAMNet 还在运行。\n暂停后继续请点“恢复采集，不重启模型”，不要点“启动监测”。")
                return
            if pipeline_running and capture_running:
                messagebox.showinfo("已经在运行", "监测已经在运行中，不需要重复启动。")
                return
        self.summary_var.set("正在启动监测：这一步会预热 YAMNet，可能等待几十秒，界面没有卡住。")

        def work() -> dict[str, Any]:
            self.client().call("/api/start", method="POST", data={}, timeout=260)
            return self.client().call("/api/status", timeout=30)

        self.run_bg("启动监测", work)

    def stop_monitor(self) -> None:
        self.summary_var.set("正在停止全部进程。")

        def work() -> dict[str, Any]:
            self.client().call("/api/stop", method="POST", data={}, timeout=120)
            return self.client().call("/api/status", timeout=30)

        self.run_bg("停止监测", work)

    def stop_capture_only(self) -> None:
        if self.last_status:
            state, _description, action = self.compute_state(self.last_status)
            if state != "RUNNING":
                messagebox.showinfo("当前不能暂停采集", f"当前状态：{state}\n{action}")
                return
        self.summary_var.set("正在暂停采集：pipeline/YAMNet 会继续运行，等处理追平后可以恢复采集。")
        click_started = time.perf_counter()
        self.append_realtime_push_log(f"[{now_text_ms()}] 点击暂停采集按钮")

        def work() -> dict[str, Any]:
            result = self.client().call("/api/stop-capture", method="POST", data={}, timeout=8)
            self.append_realtime_push_log(
                f"[{now_text_ms()}] /api/stop-capture 返回，耗时 {int((time.perf_counter() - click_started) * 1000)} ms"
            )
            return result

        self.run_bg("暂停采集", work)

    def start_capture_only(self) -> None:
        if self.last_status:
            state, _description, action = self.compute_state(self.last_status)
            if state == "ERROR_DISK_FULL":
                messagebox.showwarning("磁盘空间不足", action)
                return
            if state != "PAUSED_CAPTURE":
                messagebox.showinfo("当前不能恢复采集", f"当前状态：{state}\n{action}")
                return
        self.summary_var.set("正在恢复采集：只启动 RTL-SDR，不重启 YAMNet。")

        def work() -> dict[str, Any]:
            self.client().call("/api/start-capture", method="POST", data={}, timeout=90)
            return self.client().call("/api/status", timeout=30)

        self.run_bg("恢复采集", work)

    def clear_runtime_data(self) -> None:
        if not messagebox.askyesno("确认清空", "会停止监测并删除历史 IQ/WAV/CSV/日志/报警事件。\n代码和模型不会删除。\n\n确定从零开始吗？"):
            return

        def work() -> dict[str, Any]:
            self.client().call("/api/clear-runtime", method="POST", data={}, timeout=180)
            return self.client().call("/api/status", timeout=30)

        self.run_bg("清空历史", work)

    def apply_config_to_ui(self, env: dict[str, str], target: dict[str, Any]) -> None:
        self.loading_config = True
        self.group_start_var.set(str(target.get("group_start", "118M")))
        self.group_width_var.set(str(target.get("group_width", "2M")))
        self.sample_rate_var.set(str(target.get("sample_rate", "2.048M")))
        self.duration_var.set(str(target.get("duration", "5")))
        self.interval_var.set(str(target.get("interval", "0")))
        self.gain_var.set(str(target.get("gain", "30")))
        targets = target.get("target_freqs", [])
        if isinstance(targets, str):
            targets = [item.strip() for item in targets.replace(",", "\n").splitlines() if item.strip()]
        self.target_text.delete("1.0", "end")
        self.target_text.insert("1.0", "\n".join(str(item) for item in targets))
        self.target_text.edit_modified(False)
        self.fixed_energy_var.set(env.get("FIXED_ENERGY_CHECK", "0") == "1")
        self.unknown_scan_var.set(env.get("ENABLE_UNKNOWN_SCAN", "0") == "1")
        self.yamnet_var.set(env.get("ENABLE_YAMNET", "1") == "1")
        self.warmup_var.set(env.get("WARMUP_YAMNET_ON_START", "1") == "1")
        self.cross_iq_var.set(env.get("ENABLE_CROSS_IQ_ALARM", "1") == "1")
        self.delete_no_signal_var.set(env.get("DELETE_NO_SIGNAL", "0") == "1")
        self.unknown_every_var.set(env.get("UNKNOWN_SCAN_EVERY_N_FILES", "5"))
        self.cross_window_var.set(env.get("CROSS_IQ_WINDOW_FILES", "5"))
        self.cross_ratio_var.set(env.get("CROSS_IQ_BAD_RATIO", "0.60"))
        self.demod_workers_var.set(env.get("DEMOD_WORKERS", "1"))
        self.loading_config = False

    def compute_state(self, status: dict[str, Any]) -> tuple[str, str, str]:
        processes = status.get("processes", {})
        counts = status.get("counts", {})
        disk = status.get("disk", {})
        operation = status.get("operation", {})
        running = {name: bool(processes.get(name, {}).get("running")) for name in ("cloud", "pipeline", "capture")}
        machine_state = str(status.get("machine_state") or "UNKNOWN").upper()
        capture_rows = counts.get("capture_rows", "未知") if isinstance(counts, dict) else "未知"
        processed_iq = counts.get("processed_iq_files", "未知") if isinstance(counts, dict) else "未知"
        pending_iq = counts.get("pending_iq_files", "未知") if isinstance(counts, dict) else "未知"
        disk_used = float(disk.get("used_percent", 0) or 0)
        disk_free = float(disk.get("free_gb", 999) or 999)

        if disk_used >= 95 or disk_free < 1:
            return (
                "ERROR_DISK_FULL",
                f"磁盘空间不足：已用 {disk_used:.1f}%，剩余 {disk_free:.2f} GB。",
                "请先点“清空历史，从零开始”，当前禁止启动/恢复采集。",
            )

        if operation.get("running"):
            kind = operation.get("kind", "operation")
            elapsed = operation.get("elapsed_sec", 0)
            if kind == "start":
                return (
                    "STARTING",
                    f"香橙派已收到启动命令，正在后台启动/预热，已等待 {elapsed} 秒。",
                    "等待状态自动变为 RUNNING；如需中止可点“全部停止”。",
                )
            return (
                "BUSY",
                f"香橙派正在执行后台任务 {kind}，已等待 {elapsed} 秒。",
                "请等待任务结束。",
            )

        if machine_state == "STOPPED" or not any(running.values()):
            return (
                "STOPPED",
                "全部进程已停止。",
                "修改频点后先保存，再点“启动监测”。",
            )

        if machine_state == "RUNNING" or all(running.values()):
            return (
                "RUNNING",
                f"正常运行：采集 {capture_rows} 段，已处理 IQ {processed_iq} 个，待处理 {pending_iq} 个。",
                "保持运行即可。",
            )

        if machine_state == "PAUSED_CAPTURE" or (running.get("pipeline") and not running.get("capture")):
            return (
                "PAUSED_CAPTURE",
                f"采集已暂停，pipeline/YAMNet 仍保持热启动，待处理完整 IQ：{pending_iq}。",
                "可以点“恢复采集，不重启模型”。",
            )

        return (
            "ERROR_PARTIAL",
            "进程状态不一致，可能有进程异常退出。",
            "建议点“全部停止”，再重新启动监测。",
        )

    def set_button_state(self, widget: ttk.Button, enabled: bool) -> None:
        widget.configure(state=("normal" if enabled and not self.busy else "disabled"))

    def apply_disconnected_state(self) -> None:
        for widget in (self.start_button, self.pause_button, self.resume_button, self.stop_button, self.clear_button):
            widget.configure(state="disabled")
        self.save_button.configure(state="normal")

    def apply_state_machine(self, state: str) -> None:
        can_save = state not in {"BUSY", "STARTING"} and not self.busy
        can_start = state == "STOPPED" and not self.config_dirty
        can_pause = state == "RUNNING"
        can_resume = state == "PAUSED_CAPTURE"
        can_stop = state not in {"STOPPED"} or self.busy
        can_clear = state in {"STOPPED", "PAUSED_CAPTURE", "ERROR_DISK_FULL", "ERROR_PARTIAL"}

        self.set_button_state(self.save_button, can_save)
        self.set_button_state(self.start_button, can_start)
        self.set_button_state(self.pause_button, can_pause)
        self.set_button_state(self.resume_button, can_resume)
        self.set_button_state(self.stop_button, can_stop)
        self.set_button_state(self.clear_button, can_clear)

    def render_operation_status(self, status: dict[str, Any]) -> None:
        operation = status.get("operation", {})
        if operation.get("running"):
            kind = operation.get("kind", "operation")
            elapsed = operation.get("elapsed_sec", 0)
            if kind == "start":
                self.operation_var.set(f"远端正在后台启动/预热，已等待 {elapsed} 秒。界面可继续刷新。")
            else:
                self.operation_var.set(f"远端正在执行 {kind}，已等待 {elapsed} 秒。")
            return
        result = operation.get("result")
        if result:
            rc = result.get("returncode")
            elapsed = operation.get("elapsed_sec", 0)
            self.operation_var.set(f"上次后台任务完成：returncode={rc}，耗时 {elapsed} 秒。")
        elif not self.busy:
            self.operation_var.set("空闲")

    def render_status(self, status: dict[str, Any]) -> None:
        self.last_status = status
        counts = status.get("counts", {})
        if isinstance(counts, dict) and counts:
            self.last_counts = dict(counts)
        env = status.get("env", {})
        target = status.get("target_config", {})
        if not self.config_dirty:
            self.apply_config_to_ui(env, target)

        state, description, action = self.compute_state(status)
        if self.config_dirty and state == "STOPPED":
            action = "频点已修改，请先点“保存频点和配置到香橙派”。"
        previous_state = self.last_rendered_state
        self.summary_var.set(f"当前状态：{state}\n{description}\n推荐操作：{action}")
        self.state_var.set(f"{state} | 刷新 {now_text()}")
        self.render_operation_status(status)
        self.apply_state_machine(state)

        self.status_tree.delete(*self.status_tree.get_children())
        rows: list[tuple[str, str]] = []
        processes = status.get("processes", {})
        rows.append(("状态机", state))
        rows.append(("推荐操作", action))
        for name in ("cloud", "pipeline", "capture"):
            proc = processes.get(name, {})
            rows.append((name, f"{'RUNNING' if proc.get('running') else 'STOPPED'} pid={proc.get('pid', '')}"))
        for key, value in status.get("counts", {}).items():
            rows.append((key, str(value)))
        disk = status.get("disk", {})
        if disk:
            rows.append(("disk_used_percent", f"{disk.get('used_percent')}%"))
            rows.append(("disk_free_gb", str(disk.get("free_gb"))))
        operation = status.get("operation", {})
        if operation:
            rows.append(("operation_running", str(operation.get("running"))))
            rows.append(("operation_kind", str(operation.get("kind", ""))))
            rows.append(("operation_elapsed_sec", str(operation.get("elapsed_sec", 0))))
        rows.append(("Unknown Scan", env.get("ENABLE_UNKNOWN_SCAN", "")))
        rows.append(("启动预热", env.get("WARMUP_YAMNET_ON_START", "")))
        rows.append(("监测频点", ", ".join(str(x) for x in target.get("target_freqs", []))))
        for key, value in rows:
            self.status_tree.insert("", "end", values=(key, value))

        if "logs" in status:
            self.update_text_views(status)
        else:
            self.summary_text.delete("1.0", "end")
            self.summary_text.insert("1.0", self.make_human_summary(status))
        if state != previous_state:
            self.append_realtime_push_log(f"[{now_text_ms()}] UI 状态切换：{previous_state or 'NONE'} -> {state}")
        self.last_rendered_state = state
        self.last_full_render_time = time.time()

    def render_push_heartbeat(self, status: dict[str, Any], remote_time: float | None = None, snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
        data = snapshot or self.build_push_snapshot(status, remote_time)
        self.push_count = int(data["push_no"])
        self.last_push_time = float(data["now"])
        if data.get("has_counts"):
            text = (
                f"实时推送 {now_text_ms()} | 第 {self.push_count} 条 | "
                f"采集 {data['capture_rows']} 段，已处理IQ {data['processed_iq']} 个，待处理 {data['pending_iq']} 个 | "
                f"IQ {data['iq_files']} 个，part {data['part_files']} 个"
            )
        else:
            text = (
                f"实时推送 {now_text_ms()} | 第 {self.push_count} 条 | "
                f"轻量状态 {data['machine_state']}，详细计数约 5 秒刷新一次"
            )
        self.push_var.set(text)
        return data

    def refresh_status_snapshot(self) -> None:
        if self.refreshing:
            return
        self.refreshing = True

        def worker() -> None:
            try:
                result = self.client().call("/api/status?logs=0", timeout=10)
                status = result.get("status", {}) if isinstance(result, dict) else {}
                if isinstance(status, dict):
                    self.output.put(("STATUS_SNAPSHOT", status))
            except Exception as exc:
                self.append_realtime_push_log(f"[{now_text_ms()}] 完整状态补偿刷新失败：{exc}")
            finally:
                self.refreshing = False

        threading.Thread(target=worker, daemon=True).start()

    def push_watchdog(self) -> None:
        return

    def render_live_summary(self, status: dict[str, Any]) -> None:
        state, description, action = self.compute_state(status)
        if self.config_dirty and state == "STOPPED":
            action = "频点已修改，请先点“保存频点和配置到香橙派”。"
        previous_state = self.last_rendered_state
        self.summary_var.set(f"当前状态：{state}\n{description}\n推荐操作：{action}")
        self.state_var.set(f"{state} | 刷新 {now_text()}")
        self.render_operation_status(status)
        self.apply_state_machine(state)
        self.last_rendered_state = state

    def update_text_views(self, status: dict[str, Any]) -> None:
        logs = status.get("logs", {})
        summary_text = self.make_human_summary(status)
        raw_log = (
            "---- Pipeline ----\n"
            + logs.get("pipeline", "")
            + "\n\n---- Capture ----\n"
            + logs.get("capture", "")
            + "\n\n---- Cloud ----\n"
            + logs.get("cloud", "")
        )

        self.summary_text.delete("1.0", "end")
        self.summary_text.insert("1.0", summary_text)
        self.log_text.delete("1.0", "end")
        self.log_text.insert("1.0", raw_log)

        if self.log_window_text is not None and self.log_window_text.winfo_exists():
            self.log_window_text.delete("1.0", "end")
            self.log_window_text.insert("1.0", raw_log)
            self.log_window_text.see("end")

    def make_human_summary(self, status: dict[str, Any]) -> str:
        counts = status.get("counts", {})
        logs = status.get("logs", {})
        target = status.get("target_config", {})
        processes = status.get("processes", {})
        env = status.get("env", {})
        disk = status.get("disk", {})
        state, description, action = self.compute_state(status)

        running_names = [
            name
            for name in ("cloud", "pipeline", "capture")
            if processes.get(name, {}).get("running")
        ]
        capture_rows = counts.get("capture_rows", "未知") if isinstance(counts, dict) else "未知"
        processed_iq = counts.get("processed_iq_files", "未知") if isinstance(counts, dict) else "未知"
        pending_iq = counts.get("pending_iq_files", "未知") if isinstance(counts, dict) else "未知"
        targets = ", ".join(str(x) for x in target.get("target_freqs", [])) or "未配置"

        lines = [
            "【运行状态】",
            f"状态机：{state}",
            f"状态说明：{description}",
            f"推荐操作：{action}",
            f"运行进程：{', '.join(running_names) if running_names else '全部停止'}",
            f"监测频点：{targets}",
            f"Unknown Scan：{'开' if env.get('ENABLE_UNKNOWN_SCAN') == '1' else '关'}",
            f"解调并行数：{env.get('DEMOD_WORKERS', '1')}",
            f"磁盘：已用 {disk.get('used_percent', '未知')}%，剩余 {disk.get('free_gb', '未知')} GB",
            "",
            "【处理进度】",
            f"采集段数：{capture_rows}",
            f"已处理 IQ：{processed_iq}",
            f"待处理完整 IQ：{pending_iq}",
            f"pipeline 结果行：{counts.get('pipeline_rows', '未知')}",
            f"IQ 文件：{counts.get('iq_files', '未知')} 个",
            f"未写完 .part：{counts.get('part_files', '未知')} 个",
        ]
        if isinstance(pending_iq, (int, float)) and pending_iq >= 20:
            lines.extend([
                "",
                "【提示】",
                "处理已经明显落后采集。",
                "建议先点“暂停采集，让处理追完”。",
                "如果想立刻全部停掉，再点“全部停止”。",
            ])
        lines.extend([
            "",
            "【报警】",
            f"报警事件数：{counts.get('event_rows', 0)}",
            f"Cross-IQ 行数：{counts.get('cross_rows', 0)}",
            "",
            "【最近关键事件】",
        ])

        event_text = logs.get("events", "").strip()
        if event_text:
            last_event = event_text.splitlines()[-1]
            freq = self.extract_between(last_event, '"frequency_hz": "', '"')
            trig = self.extract_between(last_event, '"triggered": "', '"')
            lines.append(f"最近报警频点：{freq or '未知'}")
            lines.append(f"最近报警触发：{trig or '未知'}")
        else:
            lines.append("暂无报警事件")

        pipeline = logs.get("pipeline", "")
        key_lines = []
        for line in pipeline.splitlines():
            if any(word in line for word in ("YAMNet result", "Cross-IQ alarm state", "Unknown scan", "Decision:", "ERROR")):
                key_lines.append(line)
        if key_lines:
            lines.append("")
            lines.append("最近处理摘要：")
            lines.extend(key_lines[-8:])

        return "\n".join(lines)

    @staticmethod
    def extract_between(text: str, start: str, end: str) -> str:
        pos = text.find(start)
        if pos < 0:
            return ""
        pos += len(start)
        end_pos = text.find(end, pos)
        if end_pos < 0:
            return text[pos:]
        return text[pos:end_pos]

    def drain_output(self) -> None:
        while True:
            try:
                item = self.output.get_nowait()
            except queue.Empty:
                break
            if not isinstance(item, tuple):
                kind, payload, label = "MESSAGE", item, ""
            else:
                kind = item[0]
                payload = item[1] if len(item) > 1 else ""
                label = item[2] if len(item) > 2 else ""
            branch_started = time.perf_counter()
            if kind == "STATUS":
                self.maybe_schedule_alarm_artifact(payload)
                self.render_status(payload)
                self.render_push_heartbeat(payload)
            elif kind == "STATUS_SNAPSHOT":
                self.maybe_schedule_alarm_artifact(payload)
                self.render_status(payload)
                self.render_push_heartbeat(payload)
            elif kind == "STATUS_PUSH":
                self.event_stream_connected = True
                remote_time = item[2] if isinstance(item, tuple) and len(item) > 2 else None
                received_at = time.time()
                worker_received_at = item[3] if isinstance(item, tuple) and len(item) > 3 else received_at
                worker_gap_ms = item[4] if isinstance(item, tuple) and len(item) > 4 else None
                source = item[5] if isinstance(item, tuple) and len(item) > 5 else "sse"
                queue_delay_ms = int((received_at - float(worker_received_at)) * 1000)
                remote_numeric = float(remote_time) if isinstance(remote_time, (int, float)) else 0.0
                if source == "sse" and remote_numeric and remote_numeric + 0.2 < self.last_status_remote_time:
                    self.append_realtime_push_log(
                        f"[{now_text_ms()}] drop stale sse remote={time.strftime('%H:%M:%S', time.localtime(remote_numeric))} "
                        f"last={time.strftime('%H:%M:%S', time.localtime(self.last_status_remote_time))} "
                        f"worker_gap_ms={worker_gap_ms if worker_gap_ms is not None else '-'}"
                    )
                    continue
                snapshot = self.build_push_snapshot(payload, remote_time, now=received_at)
                previous_state = self.last_rendered_state
                queue_depth = None
                try:
                    queue_depth = self.output.qsize()
                except Exception:
                    queue_depth = None
                self.append_realtime_push_log(
                    f"[{now_text_ms()}] recv#{snapshot['push_no']} remote={snapshot['remote_text']} "
                    f"gap_ms={snapshot['gap_ms'] if snapshot['gap_ms'] is not None else '-'} "
                    f"state={snapshot['machine_state']} capture={snapshot['capture_rows']} "
                    f"processed_iq={snapshot['processed_iq']} pending_iq={snapshot['pending_iq']} "
                    f"iq_files={snapshot['iq_files']} part_files={snapshot['part_files']} "
                    f"queue={queue_depth if queue_depth is not None else '-'} "
                    f"source={source} "
                    f"worker_gap_ms={worker_gap_ms if worker_gap_ms is not None else '-'} "
                    f"queue_delay_ms={queue_delay_ms}"
                )
                render_started = time.time()
                self.render_push_heartbeat(payload, remote_time=remote_time, snapshot=snapshot)
                self.render_live_summary(payload)
                need_full_render = (
                    bool(snapshot.get("has_counts"))
                    and (
                        snapshot["machine_state"] != previous_state
                        or self.last_full_render_time == 0.0
                        or (render_started - self.last_full_render_time) >= 5.0
                    )
                )
                if need_full_render:
                    self.render_status(payload)
                    self.last_full_render_time = time.time()
                render_ms = int(round((time.time() - render_started) * 1000))
                self.append_realtime_push_log(
                    f"[{now_text_ms()}] done#{snapshot['push_no']} remote={snapshot['remote_text']} "
                    f"render_ms={render_ms} state={snapshot['machine_state']} capture={snapshot['capture_rows']} "
                    f"processed_iq={snapshot['processed_iq']} pending_iq={snapshot['pending_iq']} "
                    f"iq_files={snapshot['iq_files']} part_files={snapshot['part_files']}"
                )
                if remote_numeric:
                    self.last_status_remote_time = max(self.last_status_remote_time, remote_numeric)
            elif kind == "ARTIFACT_STATUS":
                self.operation_var.set(str(payload))
                self.append_realtime_push_log(f"[{now_text_ms()}] {payload}")
            elif kind == "ARTIFACT_READY":
                self.operation_var.set(str(payload))
                self.append_realtime_push_log(f"[{now_text_ms()}] {payload}")
                self.schedule_alarm_records_refresh()
            elif kind == "CONFIG":
                data = payload
                self.apply_config_to_ui(data.get("env", {}), data.get("target_config", {}))
                if "保存" in str(label):
                    self.config_dirty = False
                    self.summary_var.set("配置已保存到香橙派。可以启动监测。")
                self.state_var.set(f"配置已更新 {now_text()}")
            elif kind == "OPERATION":
                if self.last_status and self.last_status.get("operation", {}).get("running"):
                    self.render_operation_status(self.last_status)
                else:
                    self.operation_var.set(str(payload))
            elif kind == "REFRESH_DONE":
                self.operation_var.set(f"刷新完成 {now_text_ms()}，耗时 {payload} ms。实时状态优先走香橙派推送。")
            elif kind == "SSE_CONNECTED":
                if not self.event_stream_connected:
                    self.event_stream_connected = True
                    self.operation_var.set(f"实时推送已连接 {now_text_ms()}，香橙派会主动上报状态。")
                    self.push_var.set(f"实时推送已连接 {now_text_ms()}，等待第一条状态...")
            elif kind == "SSE_DISCONNECTED":
                self.event_stream_connected = False
                self.operation_var.set(f"实时推送断开，正在自动重连：{payload}")
                self.push_var.set(f"实时推送断开 {now_text_ms()}，正在自动重连...")
                self.refresh_status_snapshot()
            else:
                text = str(payload)
                self.log_text.insert("end", text)
                self.log_text.see("end")
                if self.log_window_text is not None and self.log_window_text.winfo_exists():
                    self.log_window_text.insert("end", text)
                    self.log_window_text.see("end")
                self.state_var.set(text.strip())
                if "刷新状态 失败" in text:
                    pass
            branch_ms = int((time.perf_counter() - branch_started) * 1000)
            if branch_ms >= 50:
                self.append_realtime_push_log(f"[{now_text_ms()}] GUI 分支耗时 {branch_ms} ms kind={kind}")
        self.after(200, self.drain_output)

    def schedule_auto_refresh(self, delay_ms: int) -> None:
        return

    def auto_refresh(self) -> None:
        self.auto_refresh_job = None


def main() -> None:
    app = UpperControl()
    app.mainloop()


if __name__ == "__main__":
    main()

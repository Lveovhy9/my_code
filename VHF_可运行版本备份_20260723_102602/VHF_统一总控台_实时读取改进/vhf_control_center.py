# -*- coding: utf-8 -*-
"""
Single-window control center for the VHF RTL-SDR workflow.

This is intentionally separate from vhf_workflow_dashboard.py.  The older
dashboard remains as a simple launcher; this file provides a more app-like
workspace with tabs for capture configuration, monitoring, status, and logs.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Literal


ROOT_DIR = Path(__file__).resolve().parent
CAPTURE_DIR = ROOT_DIR / "rtl_iq_capture_windows"
MONITOR_DIR = ROOT_DIR / "am解调算法"
DEFAULT_PLAN_FILE = CAPTURE_DIR / "capture_plan_example.json"
IQ_OUTPUT = CAPTURE_DIR / "iq_output"
LOCAL_EVENTS = MONITOR_DIR / "local_alarm_events.jsonl"
ALARM_TABLE = MONITOR_DIR / "yamnet_alarm_results.csv"
NORMAL_DATASET_GUI = MONITOR_DIR / "normal_dataset_collector_gui.py"
NORMAL_DATASET_BUILD = MONITOR_DIR / "build_normal_yamnet_dataset.py"
NORMAL_DATASET_ROOT = MONITOR_DIR / "yamnet_normal_dataset"
NORMAL_DEMOD_DIR = MONITOR_DIR / "normal_dataset_demod_wav"
NORMAL_METADATA_CSV = MONITOR_DIR / "normal_dataset_metadata.csv"
NORMAL_FREQ_TABLE = MONITOR_DIR / "normal_dataset_detected_freqs.csv"


DEFAULT_PROFILE = {
    "name": "tower_main",
    "center_freq": "120.4M",
    "sample_rate": "2.048M",
    "duration": 10,
    "interval": 2,
    "gain": "30",
    "tuner_bandwidth": "0",
}


def env_utf8() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def now_text() -> str:
    return time.strftime("%H:%M:%S")


def load_profiles(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return [dict(DEFAULT_PROFILE)]
    payload = json.loads(path.read_text(encoding="utf-8"))
    entries = payload.get("profiles", []) if isinstance(payload, dict) else payload
    profiles: list[dict[str, object]] = []
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            continue
        profile = dict(DEFAULT_PROFILE)
        profile.update(entry)
        for key, default_value in DEFAULT_PROFILE.items():
            if str(profile.get(key, "")).strip() == "":
                profile[key] = default_value
        if not str(profile.get("name", "")).strip():
            profile["name"] = f"profile{index}"
        profiles.append(profile)
    return profiles or [dict(DEFAULT_PROFILE)]


def save_profiles(path: Path, profiles: list[dict[str, object]]) -> None:
    path.write_text(json.dumps({"profiles": profiles}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


LogKind = Literal["capture", "monitor", "dataset"]


class Runner:
    def __init__(self, name: str, cwd: Path, output: queue.Queue[tuple[LogKind, str]], kind: LogKind) -> None:
        self.name = name
        self.cwd = cwd
        self.output = output
        self.kind = kind
        self.process: subprocess.Popen[str] | None = None

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start(self, command: list[str]) -> None:
        if self.running():
            self.output.put((self.kind, f"[{now_text()}] {self.name} 已在运行\n"))
            return
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        self.process = subprocess.Popen(
            command,
            cwd=str(self.cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env_utf8(),
            creationflags=flags,
        )
        self.output.put((self.kind, f"[{now_text()}] 启动 {self.name}\n"))
        threading.Thread(target=self._pump, daemon=True).start()

    def run_once(self, command: list[str]) -> None:
        def worker() -> None:
            proc = subprocess.Popen(
                command,
                cwd=str(self.cwd),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env_utf8(),
            )
            assert proc.stdout is not None
            self.output.put((self.kind, f"[{now_text()}] 执行 {self.name}\n"))
            for line in proc.stdout:
                self.output.put((self.kind, f"[{self.name}] {line}"))
            self.output.put((self.kind, f"[{now_text()}] {self.name} 退出，代码 {proc.wait()}\n"))

        threading.Thread(target=worker, daemon=True).start()

    def stop(self) -> None:
        if not self.running():
            self.output.put((self.kind, f"[{now_text()}] {self.name} 未运行\n"))
            return
        assert self.process is not None
        self.output.put((self.kind, f"[{now_text()}] 正在停止 {self.name}...\n"))
        self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)
        self.output.put((self.kind, f"[{now_text()}] {self.name} 已停止\n"))

    def _pump(self) -> None:
        assert self.process is not None
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.output.put((self.kind, f"[{self.name}] {line}"))
        self.output.put((self.kind, f"[{now_text()}] {self.name} 退出，代码 {self.process.wait()}\n"))


class ControlCenter(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("VHF RTL-SDR 控制中心")
        self.geometry("1220x780")
        self.minsize(1040, 680)

        self.output: queue.Queue[tuple[LogKind, str]] = queue.Queue()
        self.capture_runner = Runner("采集", CAPTURE_DIR, self.output, "capture")
        self.device_runner = Runner("设备查询", CAPTURE_DIR, self.output, "capture")
        self.cloud_runner = Runner("本地云端", MONITOR_DIR, self.output, "monitor")
        self.pipeline_runner = Runner("监听流水线", MONITOR_DIR, self.output, "monitor")
        self.dataset_runner = Runner("训练数据采集", MONITOR_DIR, self.output, "dataset")
        self.dataset_gui_process: subprocess.Popen[str] | None = None

        self.plan_path = DEFAULT_PLAN_FILE
        self.plan_path_var = tk.StringVar(value=str(self.plan_path))
        self.profiles = load_profiles(self.plan_path)
        self.selected = 0
        self.loading_profile = False
        self.status_var = tk.StringVar()

        self.dll_var = tk.StringVar(value=str(CAPTURE_DIR / "rtlsdr.dll"))
        self.out_dir_var = tk.StringVar(value=str(IQ_OUTPUT))
        self.device_var = tk.StringVar(value="0")
        self.ppm_var = tk.StringVar(value="0")
        self.repeat_var = tk.StringVar(value="0")
        self.cycle_interval_var = tk.StringVar(value="5")
        self.segment_seconds_var = tk.StringVar(value="5")
        self.profile_vars = {key: tk.StringVar() for key in DEFAULT_PROFILE}

        self.watch_dir_var = tk.StringVar(value=str(IQ_OUTPUT))
        self.fixed_channels_var = tk.StringVar(value="119.6M")
        self.delete_no_signal_var = tk.BooleanVar(value=True)
        self.dataset_input_dir_var = tk.StringVar(value=r"\\192.168.88.100\airband")
        self.dataset_delete_no_signal_var = tk.BooleanVar(value=True)

        self.configure_style()
        self.build()
        self.load_profile(0)
        self.refresh_profile_table()
        self.refresh_files()
        self.after(200, self.drain_output)
        self.after(600, self.refresh_status)

    def configure_style(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        bg = "#f4f6f8"
        ink = "#172033"
        accent = "#2563eb"
        self.configure(bg=bg)
        style.configure(".", font=("Microsoft YaHei UI", 10))
        style.configure("TFrame", background=bg)
        style.configure("Header.TFrame", background=ink)
        style.configure("Header.TLabel", background=ink, foreground="white", font=("Microsoft YaHei UI", 16, "bold"))
        style.configure("Sub.TLabel", background=bg, foreground=ink, font=("Microsoft YaHei UI", 11, "bold"))
        style.configure("TNotebook", background=bg, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(18, 8), font=("Microsoft YaHei UI", 10))
        style.map("TNotebook.Tab", background=[("selected", "white")], foreground=[("selected", accent)])
        style.configure("Treeview", rowheight=26, font=("Consolas", 9))
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("Status.TLabel", background=bg, foreground="#334155", font=("Consolas", 10))

    def build(self) -> None:
        header = ttk.Frame(self, style="Header.TFrame", padding=(16, 12))
        header.pack(fill="x")
        ttk.Label(header, text="VHF RTL-SDR 控制中心", style="Header.TLabel").pack(side="left")

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True, padx=12, pady=12)
        self.capture_tab = ttk.Frame(self.tabs, padding=12)
        self.monitor_tab = ttk.Frame(self.tabs, padding=12)
        self.dataset_tab = ttk.Frame(self.tabs, padding=12)
        self.files_tab = ttk.Frame(self.tabs, padding=12)
        self.log_tab = ttk.Frame(self.tabs, padding=12)
        self.tabs.add(self.capture_tab, text="采集配置")
        self.tabs.add(self.monitor_tab, text="监测运行")
        self.tabs.add(self.dataset_tab, text="训练数据")
        self.tabs.add(self.files_tab, text="文件状态")
        self.tabs.add(self.log_tab, text="日志")

        self.build_capture_tab()
        self.build_monitor_tab()
        self.build_dataset_tab()
        self.build_files_tab()
        self.build_log_tab()

        ttk.Label(self, textvariable=self.status_var, style="Status.TLabel", anchor="w").pack(fill="x", padx=12, pady=(0, 8))

    def build_capture_tab(self) -> None:
        self.capture_tab.columnconfigure(1, weight=1)
        self.capture_tab.rowconfigure(0, weight=1)

        left = ttk.Frame(self.capture_tab)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        right = ttk.Frame(self.capture_tab)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(1, weight=1)

        ttk.Label(left, text="频点计划", style="Sub.TLabel").pack(anchor="w")
        plan_row = ttk.Frame(left)
        plan_row.pack(fill="x", pady=(6, 8))
        ttk.Entry(plan_row, textvariable=self.plan_path_var, state="readonly").pack(side="left", fill="x", expand=True)
        ttk.Button(plan_row, text="打开", command=self.open_plan).pack(side="left", padx=(6, 0))
        ttk.Button(plan_row, text="另存为", command=self.save_plan_as).pack(side="left", padx=(6, 0))
        self.profile_tree = ttk.Treeview(left, columns=("name", "freq", "duration", "gain"), show="headings", height=16)
        for col, text, width in (("name", "名称", 120), ("freq", "频率", 90), ("duration", "秒", 55), ("gain", "增益", 55)):
            self.profile_tree.heading(col, text=text)
            self.profile_tree.column(col, width=width, anchor="e" if col != "name" else "w")
        self.profile_tree.pack(fill="both", expand=True, pady=(6, 8))
        self.profile_tree.bind("<<TreeviewSelect>>", self.on_profile_select)

        row = ttk.Frame(left)
        row.pack(fill="x")
        for text, cmd in (("新增", self.add_profile), ("复制", self.copy_profile), ("删除", self.delete_profile), ("上移", lambda: self.move_profile(-1)), ("下移", lambda: self.move_profile(1))):
            ttk.Button(row, text=text, command=cmd).pack(side="left", padx=(0, 5))

        ttk.Label(right, text="当前频点", style="Sub.TLabel").grid(row=0, column=0, columnspan=4, sticky="w")
        fields = [
            ("name", "名称"), ("center_freq", "中心频率"), ("sample_rate", "采样率"),
            ("duration", "采集秒数"), ("interval", "切换等待"), ("gain", "增益"), ("tuner_bandwidth", "调谐带宽"),
        ]
        for idx, (key, label) in enumerate(fields, start=1):
            r = (idx + 1) // 2
            c = 0 if idx % 2 else 2
            ttk.Label(right, text=label).grid(row=r, column=c, sticky="w", pady=5, padx=(0, 6))
            ttk.Entry(right, textvariable=self.profile_vars[key]).grid(row=r, column=c + 1, sticky="ew", pady=5, padx=(0, 14))
            self.profile_vars[key].trace_add("write", lambda *_: self.save_form())

        ttk.Separator(right).grid(row=6, column=0, columnspan=4, sticky="ew", pady=14)
        ttk.Label(right, text="采集参数", style="Sub.TLabel").grid(row=7, column=0, columnspan=4, sticky="w")
        self.entry(right, 8, 0, "rtlsdr.dll", self.dll_var, browse=self.pick_dll)
        self.entry(right, 9, 0, "输出目录", self.out_dir_var, browse=self.pick_out)
        self.entry(right, 10, 0, "设备编号", self.device_var)
        self.entry(right, 10, 2, "PPM", self.ppm_var)
        self.entry(right, 11, 0, "循环次数", self.repeat_var)
        self.entry(right, 11, 2, "轮次等待", self.cycle_interval_var)

        self.entry(right, 12, 0, "segment seconds", self.segment_seconds_var)

        actions = ttk.Frame(right)
        actions.grid(row=13, column=0, columnspan=4, sticky="ew", pady=(16, 0))
        for text, cmd in (
            ("保存计划", self.save_plan),
            ("开始采集", self.start_capture),
            ("停止采集", self.capture_runner.stop),
            ("列出设备", self.list_devices),
            ("列出增益", self.list_gains),
        ):
            ttk.Button(actions, text=text, command=cmd).pack(side="left", padx=(0, 8))

    def build_monitor_tab(self) -> None:
        self.monitor_tab.columnconfigure(1, weight=1)
        ttk.Label(self.monitor_tab, text="监测输入", style="Sub.TLabel").grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(self.monitor_tab, text="监听目录").grid(row=1, column=0, sticky="w", pady=8)
        ttk.Entry(self.monitor_tab, textvariable=self.watch_dir_var).grid(row=1, column=1, sticky="ew", pady=8, padx=(8, 8))
        ttk.Button(self.monitor_tab, text="选择", command=self.pick_watch).grid(row=1, column=2, pady=8)
        ttk.Checkbutton(self.monitor_tab, text="无信号后删除 IQ 和同名 JSON", variable=self.delete_no_signal_var).grid(row=2, column=1, sticky="w", pady=4)

        ttk.Separator(self.monitor_tab).grid(row=3, column=0, columnspan=3, sticky="ew", pady=16)
        ttk.Label(self.monitor_tab, text="运行控制", style="Sub.TLabel").grid(row=4, column=0, columnspan=3, sticky="w")
        buttons = ttk.Frame(self.monitor_tab)
        buttons.grid(row=5, column=0, columnspan=3, sticky="ew", pady=10)
        for text, cmd in (
            ("启动本地云端", self.start_cloud),
            ("停止本地云端", self.cloud_runner.stop),
            ("启动监听流水线", self.start_pipeline),
            ("停止监听流水线", self.pipeline_runner.stop),
            ("一键启动监测", self.start_monitor_all),
            ("一键停止监测", self.stop_monitor_all),
        ):
            ttk.Button(buttons, text=text, command=cmd).pack(side="left", padx=(0, 8))

        ttk.Label(self.monitor_tab, text="说明", style="Sub.TLabel").grid(row=6, column=0, columnspan=3, sticky="w", pady=(20, 6))
        note = (
            "监听流水线会读取上方目录里的 .iq 文件，完成信号判断、AM 解调、YAMNet 判别和本地报警上传。\n"
            "默认监听目录已经指向本机采集输出目录；如果使用共享目录，可以在这里改成网络路径。"
        )
        ttk.Label(self.monitor_tab, text=note, justify="left").grid(row=7, column=0, columnspan=3, sticky="w")

    def build_dataset_tab(self) -> None:
        self.dataset_tab.columnconfigure(1, weight=1)
        self.dataset_tab.rowconfigure(12, weight=1)

        ttk.Label(self.dataset_tab, text="Normal 训练数据采集", style="Sub.TLabel").grid(row=0, column=0, columnspan=3, sticky="w")
        note = (
            "这里用于把 IQ 文件构建成 YAMNet normal 类训练样本。\n"
            "默认输入目录是虚拟机共享目录 \\\\192.168.88.100\\airband；虚拟机没开时不要启动采集。\n"
            "采集界面默认不会自动扫描共享目录，避免虚拟机未启动时卡住。"
        )
        ttk.Label(self.dataset_tab, text=note, justify="left").grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 16))

        ttk.Label(self.dataset_tab, text="输入 IQ 目录").grid(row=2, column=0, sticky="w", pady=6, padx=(0, 8))
        ttk.Entry(self.dataset_tab, textvariable=self.dataset_input_dir_var).grid(row=2, column=1, sticky="ew", pady=6)
        ttk.Checkbutton(
            self.dataset_tab,
            text="无信号后删除 IQ 和同名 JSON",
            variable=self.dataset_delete_no_signal_var,
        ).grid(row=3, column=1, sticky="w", pady=4)

        buttons = ttk.Frame(self.dataset_tab)
        buttons.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(10, 18))
        for text, cmd in (
            ("启动数据集采集", self.start_dataset_collect),
            ("停止数据集采集", self.dataset_runner.stop),
            ("打开训练数据采集界面", self.open_dataset_collector),
            ("打开训练样本目录", lambda: self.open_folder(NORMAL_DATASET_ROOT)),
            ("打开完整解调 WAV 目录", lambda: self.open_folder(NORMAL_DEMOD_DIR)),
        ):
            ttk.Button(buttons, text=text, command=cmd).pack(side="left", padx=(0, 8))

        ttk.Separator(self.dataset_tab).grid(row=5, column=0, columnspan=3, sticky="ew", pady=14)
        ttk.Label(self.dataset_tab, text="输出位置", style="Sub.TLabel").grid(row=6, column=0, columnspan=3, sticky="w")
        outputs = (
            ("训练切片", NORMAL_DATASET_ROOT / "normal"),
            ("完整解调 WAV", NORMAL_DEMOD_DIR),
            ("元数据 CSV", NORMAL_METADATA_CSV),
            ("频点 CSV", NORMAL_FREQ_TABLE),
        )
        for row, (label, path) in enumerate(outputs, start=7):
            ttk.Label(self.dataset_tab, text=label).grid(row=row, column=0, sticky="w", pady=5, padx=(0, 8))
            ttk.Label(self.dataset_tab, text=str(path), font=("Consolas", 9)).grid(row=row, column=1, sticky="w", pady=5)

        log_top = ttk.Frame(self.dataset_tab)
        log_top.grid(row=11, column=0, columnspan=3, sticky="ew", pady=(16, 8))
        ttk.Label(log_top, text="数据集采集日志", style="Sub.TLabel").pack(side="left")
        ttk.Button(log_top, text="清空", command=lambda: self.dataset_log_text.delete("1.0", "end")).pack(side="right")
        self.dataset_log_text = tk.Text(self.dataset_tab, wrap="word", font=("Consolas", 9), height=12)
        self.dataset_log_text.grid(row=12, column=0, columnspan=3, sticky="nsew")

    def build_files_tab(self) -> None:
        self.files_tab.rowconfigure(1, weight=1)
        self.files_tab.columnconfigure(0, weight=1)
        top = ttk.Frame(self.files_tab)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Button(top, text="刷新", command=self.refresh_files).pack(side="left")
        ttk.Button(top, text="打开 IQ 输出目录", command=lambda: os.startfile(str(IQ_OUTPUT))).pack(side="left", padx=8)  # type: ignore[attr-defined]
        self.files_tree = ttk.Treeview(self.files_tab, columns=("name", "size", "mtime"), show="headings")
        for col, text, width in (("name", "文件", 430), ("size", "大小 MB", 90), ("mtime", "修改时间", 160)):
            self.files_tree.heading(col, text=text)
            self.files_tree.column(col, width=width, anchor="e" if col != "name" else "w")
        self.files_tree.grid(row=1, column=0, sticky="nsew")

    def build_log_tab(self) -> None:
        self.log_tab.rowconfigure(1, weight=1)
        self.log_tab.columnconfigure(0, weight=1)
        self.log_tab.columnconfigure(1, weight=1)

        left_top = ttk.Frame(self.log_tab)
        left_top.grid(row=0, column=0, sticky="ew", padx=(0, 6), pady=(0, 8))
        ttk.Label(left_top, text="采集日志", style="Sub.TLabel").pack(side="left")
        ttk.Button(left_top, text="清空", command=lambda: self.capture_log_text.delete("1.0", "end")).pack(side="right")

        right_top = ttk.Frame(self.log_tab)
        right_top.grid(row=0, column=1, sticky="ew", padx=(6, 0), pady=(0, 8))
        ttk.Label(right_top, text="监测日志", style="Sub.TLabel").pack(side="left")
        ttk.Button(right_top, text="清空", command=lambda: self.monitor_log_text.delete("1.0", "end")).pack(side="right")

        self.capture_log_text = tk.Text(self.log_tab, wrap="word", font=("Consolas", 9))
        self.capture_log_text.grid(row=1, column=0, sticky="nsew", padx=(0, 6))
        self.monitor_log_text = tk.Text(self.log_tab, wrap="word", font=("Consolas", 9))
        self.monitor_log_text.grid(row=1, column=1, sticky="nsew", padx=(6, 0))

    def entry(self, parent: ttk.Frame, row: int, col: int, label: str, var: tk.StringVar, browse=None) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=col, sticky="w", pady=5, padx=(0, 6))
        span = 1 if browse is None else 2
        ttk.Entry(parent, textvariable=var).grid(row=row, column=col + 1, columnspan=span, sticky="ew", pady=5, padx=(0, 8))
        if browse is not None:
            ttk.Button(parent, text="选择", command=browse).grid(row=row, column=col + 3, sticky="e", pady=5)

    def refresh_profile_table(self) -> None:
        self.profile_tree.delete(*self.profile_tree.get_children())
        for i, profile in enumerate(self.profiles):
            self.profile_tree.insert("", "end", iid=str(i), values=(profile.get("name", ""), profile.get("center_freq", ""), profile.get("duration", ""), profile.get("gain", "")))
        if self.profiles:
            self.profile_tree.selection_set(str(self.selected))

    def load_profile(self, index: int) -> None:
        self.selected = max(0, min(index, len(self.profiles) - 1))
        self.loading_profile = True
        for key in DEFAULT_PROFILE:
            self.profile_vars[key].set(str(self.profiles[self.selected].get(key, DEFAULT_PROFILE[key])))
        self.loading_profile = False

    def save_form(self) -> None:
        if getattr(self, "loading_profile", False):
            return
        if not hasattr(self, "profile_tree") or not self.profiles:
            return
        profile: dict[str, object] = {}
        for key, var in self.profile_vars.items():
            value = var.get().strip()
            if key in {"duration", "interval"}:
                try:
                    num = float(value)
                    value = int(num) if num == int(num) else num
                except ValueError:
                    pass
            profile[key] = value
        self.profiles[self.selected] = profile
        if self.profile_tree.exists(str(self.selected)):
            self.profile_tree.item(str(self.selected), values=(profile.get("name", ""), profile.get("center_freq", ""), profile.get("duration", ""), profile.get("gain", "")))

    def on_profile_select(self, _event=None) -> None:
        sel = self.profile_tree.selection()
        if sel:
            self.load_profile(int(sel[0]))

    def add_profile(self) -> None:
        self.save_form()
        profile = dict(DEFAULT_PROFILE)
        profile["name"] = f"profile{len(self.profiles) + 1}"
        self.profiles.append(profile)
        self.selected = len(self.profiles) - 1
        self.refresh_profile_table()
        self.load_profile(self.selected)

    def copy_profile(self) -> None:
        self.save_form()
        profile = dict(self.profiles[self.selected])
        profile["name"] = f"{profile.get('name', 'profile')}_copy"
        self.profiles.insert(self.selected + 1, profile)
        self.selected += 1
        self.refresh_profile_table()
        self.load_profile(self.selected)

    def delete_profile(self) -> None:
        if len(self.profiles) <= 1:
            messagebox.showinfo("提示", "至少保留一个频点。")
            return
        del self.profiles[self.selected]
        self.selected = max(0, self.selected - 1)
        self.refresh_profile_table()
        self.load_profile(self.selected)

    def move_profile(self, delta: int) -> None:
        target = self.selected + delta
        if target < 0 or target >= len(self.profiles):
            return
        self.save_form()
        self.profiles[self.selected], self.profiles[target] = self.profiles[target], self.profiles[self.selected]
        self.selected = target
        self.refresh_profile_table()
        self.load_profile(self.selected)

    def save_plan(self) -> None:
        self.save_form()
        save_profiles(self.plan_path, self.profiles)
        self.append_log("capture", f"[{now_text()}] 已保存采集计划: {self.plan_path}\n")

    def open_plan(self) -> None:
        path_text = filedialog.askopenfilename(
            initialdir=str(CAPTURE_DIR),
            title="打开采集配置文件",
            filetypes=[("JSON 配置", "*.json"), ("所有文件", "*.*")],
        )
        if not path_text:
            return
        try:
            self.plan_path = Path(path_text)
            self.plan_path_var.set(str(self.plan_path))
            self.profiles = load_profiles(self.plan_path)
            self.selected = 0
            self.refresh_profile_table()
            self.load_profile(0)
            self.append_log("capture", f"[{now_text()}] 已打开采集计划: {self.plan_path}\n")
        except Exception as exc:
            messagebox.showerror("打开失败", str(exc))

    def save_plan_as(self) -> None:
        self.save_form()
        path_text = filedialog.asksaveasfilename(
            initialdir=str(CAPTURE_DIR),
            initialfile=self.plan_path.name,
            title="另存采集配置文件",
            defaultextension=".json",
            filetypes=[("JSON 配置", "*.json"), ("所有文件", "*.*")],
        )
        if not path_text:
            return
        self.plan_path = Path(path_text)
        self.plan_path_var.set(str(self.plan_path))
        self.save_plan()

    def pick_dll(self) -> None:
        path = filedialog.askopenfilename(initialdir=str(CAPTURE_DIR), filetypes=[("RTL-SDR DLL", "*.dll"), ("所有文件", "*.*")])
        if path:
            self.dll_var.set(path)

    def pick_out(self) -> None:
        path = filedialog.askdirectory(initialdir=str(CAPTURE_DIR))
        if path:
            self.out_dir_var.set(path)
            self.watch_dir_var.set(path)

    def pick_watch(self) -> None:
        path = filedialog.askdirectory(initialdir=str(CAPTURE_DIR))
        if path:
            self.watch_dir_var.set(path)

    def capture_command(self) -> list[str]:
        return [
            sys.executable, "-u", "rtl_iq_capture.py",
            "--dll", self.dll_var.get(),
            "--device-index", self.device_var.get() or "0",
            "--ppm", self.ppm_var.get() or "0",
            "--plan-file", str(self.plan_path),
            "--repeat", self.repeat_var.get() or "0",
            "--interval-sec", self.cycle_interval_var.get() or "5",
            "--segment-seconds", self.segment_seconds_var.get() or "0",
            "--out-dir", self.out_dir_var.get() or str(IQ_OUTPUT),
        ]

    def start_capture(self) -> None:
        self.save_plan()
        self.capture_runner.start(self.capture_command())

    def list_devices(self) -> None:
        self.device_runner.run_once([sys.executable, "-u", "rtl_iq_capture.py", "--dll", self.dll_var.get(), "--list-devices"])

    def list_gains(self) -> None:
        self.device_runner.run_once([sys.executable, "-u", "rtl_iq_capture.py", "--dll", self.dll_var.get(), "--device-index", self.device_var.get() or "0", "--list-gains"])

    def start_cloud(self) -> None:
        self.cloud_runner.start([sys.executable, "-u", "local_alarm_cloud.py", "--port", "8765", "--output", str(LOCAL_EVENTS)])

    def pipeline_command(self) -> list[str]:
        cmd = [
            sys.executable, "-u", "iq_watch_multi_am_pipeline.py",
            "--input", self.watch_dir_var.get() or str(IQ_OUTPUT),
            "--pattern", "*.iq",
            "--watch", "--ignore-existing",
            "--watch-interval-sec", "0.2",
            "--ready-checks", "1",
            "--ready-check-interval-sec", "0.2",
            "--sample-rate", "2048000",
            "--center-freq", "120400000",
            "--max-seconds", self.segment_seconds_var.get() or "1",
            "--fixed-channels", self.fixed_channels_var.get() or "119.6M",
            "--fixed-energy-check",
            "--fixed-energy-hop-size", "8192",
            "--freq-table", str(ROOT_DIR / "iq_detected_freqs.csv"),
            "--result-table", str(MONITOR_DIR / "multi_am_pipeline_results.csv"),
            "--input-format", "cu8",
            "--skip-bytes", "0",
            "--audio-rate", "16000",
            "--demod-method", "sdr-narrowband",
            "--demod-bandwidth", "10000",
            "--demod-decim", "32",
            "--demod-decim-method", "moving-average",
            "--demod-fft-size", "1024",
            "--ampfactor", "1.0",
            "--output-dir", str(MONITOR_DIR / "auto_multi_am_output"),
            "--prefix", "am",
            "--alarm-table", str(ALARM_TABLE),
            "--enable-yamnet-alert",
            "--popup-result",
            "--popup-timeout-sec", "8",
            "--yamnet-path", str(ROOT_DIR / "yamnet_1"),
            "--alarm-model-path", str(ROOT_DIR / "my_yamnet_jam_model_v6"),
            "--alarm-upload-url", "http://127.0.0.1:8765/alarm",
            "--alarm-site-id", "local-test-site",
            "--alarm-device-id", os.environ.get("COMPUTERNAME", "local-pc"),
            "--alarm-location-label", "local-test-location",
        ]
        if self.delete_no_signal_var.get():
            cmd.append("--delete-no-signal")
        return cmd

    def start_pipeline(self) -> None:
        self.pipeline_runner.start(self.pipeline_command())

    def start_monitor_all(self) -> None:
        self.start_cloud()
        self.start_pipeline()

    def stop_monitor_all(self) -> None:
        self.pipeline_runner.stop()
        self.cloud_runner.stop()

    def dataset_command(self) -> list[str]:
        cmd = [
            sys.executable, "-u", "build_normal_yamnet_dataset.py",
            "--input", self.dataset_input_dir_var.get(),
            "--pattern", "*.iq",
            "--watch",
            "--ignore-existing",
            "--input-format", "cu8",
            "--skip-bytes", "0",
            "--center-freq", "120400000",
            "--sample-rate", "2048000",
            "--max-seconds", "0",
            "--dataset-root", str(NORMAL_DATASET_ROOT),
            "--class-name", "normal",
            "--demod-dir", str(NORMAL_DEMOD_DIR),
            "--metadata-csv", str(NORMAL_METADATA_CSV),
            "--freq-table", str(NORMAL_FREQ_TABLE),
            "--audio-rate", "16000",
            "--clip-seconds", "2.0",
            "--step-seconds", "1.0",
        ]
        if self.dataset_delete_no_signal_var.get():
            cmd.append("--delete-no-signal-iq")
        return cmd

    def start_dataset_collect(self) -> None:
        if not NORMAL_DATASET_BUILD.exists():
            messagebox.showerror("缺少文件", f"找不到数据集构建脚本：\n{NORMAL_DATASET_BUILD}")
            return
        self.dataset_runner.start(self.dataset_command())

    def open_dataset_collector(self) -> None:
        if not NORMAL_DATASET_GUI.exists():
            messagebox.showerror("缺少文件", f"找不到训练数据采集界面：\n{NORMAL_DATASET_GUI}")
            return
        if self.dataset_gui_process is not None and self.dataset_gui_process.poll() is None:
            messagebox.showinfo("已打开", "训练数据采集界面已经在运行。")
            return
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        self.dataset_gui_process = subprocess.Popen(
            [sys.executable, "-u", str(NORMAL_DATASET_GUI)],
            cwd=str(MONITOR_DIR),
            creationflags=flags,
        )

    def open_folder(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        os.startfile(str(path))  # type: ignore[attr-defined]

    def refresh_files(self) -> None:
        if not hasattr(self, "files_tree"):
            return
        self.files_tree.delete(*self.files_tree.get_children())
        IQ_OUTPUT.mkdir(parents=True, exist_ok=True)
        for path in sorted(IQ_OUTPUT.glob("*.iq"), key=lambda p: p.stat().st_mtime, reverse=True)[:120]:
            stat = path.stat()
            self.files_tree.insert("", "end", values=(path.name, f"{stat.st_size / 1024 / 1024:.1f}", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime))))

    def append_log(self, kind: LogKind, text: str) -> None:
        if kind == "capture":
            widget = self.capture_log_text
        elif kind == "dataset" and hasattr(self, "dataset_log_text"):
            widget = self.dataset_log_text
        else:
            widget = self.monitor_log_text
        widget.insert("end", text)
        widget.see("end")

    def drain_output(self) -> None:
        try:
            while True:
                kind, text = self.output.get_nowait()
                self.append_log(kind, text)
        except queue.Empty:
            pass
        self.after(200, self.drain_output)

    def refresh_status(self) -> None:
        self.status_var.set(
            f"采集: {'运行中' if self.capture_runner.running() else '未运行'} | "
            f"本地云端: {'运行中' if self.cloud_runner.running() else '未运行'} | "
            f"监听流水线: {'运行中' if self.pipeline_runner.running() else '未运行'} | "
            f"训练数据: {'运行中' if self.dataset_runner.running() else '未运行'} | "
            f"监听目录: {self.watch_dir_var.get()}"
        )
        self.after(600, self.refresh_status)

    def on_close(self) -> None:
        running = self.capture_runner.running() or self.cloud_runner.running() or self.pipeline_runner.running() or self.dataset_runner.running()
        if running and not messagebox.askyesno("退出", "仍有任务运行，是否停止并退出？"):
            return
        self.capture_runner.stop()
        self.pipeline_runner.stop()
        self.cloud_runner.stop()
        self.dataset_runner.stop()
        self.destroy()


def main() -> int:
    app = ControlCenter()
    app.protocol("WM_DELETE_WINDOW", app.on_close)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

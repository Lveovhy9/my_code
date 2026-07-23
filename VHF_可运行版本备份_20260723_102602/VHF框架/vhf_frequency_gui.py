import copy
import json
import math
import os
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from urllib import request

import hashlib
import shutil
import subprocess
import sys


class VhfFrequencyApp(tk.Tk):
    START_MHZ = 118
    END_MHZ = 136
    STEP_MHZ = 2
    SAMPLE_SECONDS = 5
    WINDOW_SECONDS = 1
    BAD_RATIO = 0.6
    REALTIME_PROJECT_DIR = Path(__file__).resolve().parent.parent / "VHF_统一总控台_实时读取改进"
    LOCAL_ALARM_ARTIFACT_DIR = REALTIME_PROJECT_DIR / "alarm_artifacts"
    UNIVERSAL_ANALYZER_DIR = Path(__file__).resolve().parent.parent / "universal_iq_analyzer"
    UNIVERSAL_ANALYZER_PYTHON = UNIVERSAL_ANALYZER_DIR / ".venv" / "Scripts" / "python.exe"
    SPECTROGRAM_WORK_DIR = Path(__file__).resolve().parent.parent / "_alarm_spectrogram_worker_tmp"
    ALARM_SPECTROGRAM_BANDWIDTH_HZ = 50_000.0
    ALARM_SPECTROGRAM_FFT_SIZE = 1024

    STATUS_META = {
        "unconfigured": {
            "label": "未配置",
            "fill": "#f8fafc",
            "accent": "#94a3b8",
            "badge": "#8b949e",
            "bullet": "#64748b",
        },
        "configured": {
            "label": "已配置",
            "fill": "#eff6ff",
            "accent": "#2b78d6",
            "badge": "#2b78d6",
            "bullet": "#2b78d6",
        },
        "monitoring": {
            "label": "监测中",
            "fill": "#f0fdf4",
            "accent": "#34a853",
            "badge": "#34a853",
            "bullet": "#64748b",
        },
        "signal": {
            "label": "检测到信号",
            "fill": "#fff7ed",
            "accent": "#f9733d",
            "badge": "#f9733d",
            "bullet": "#64748b",
        },
        "alarm": {
            "label": "报警",
            "fill": "#fef2f2",
            "accent": "#dc2626",
            "badge": "#dc2626",
            "bullet": "#dc2626",
        },
    }
    STATUS_PRIORITY = {
        "unconfigured": 0,
        "configured": 1,
        "monitoring": 2,
        "signal": 3,
        "alarm": 4,
    }

    def __init__(self):
        super().__init__()

        self.title("VHF频段监测配置")
        self.minsize(1280, 760)
        self.geometry("1480x860")
        self.configure(bg="#f7f9fc")

        self.partitions = [
            (start, start + self.STEP_MHZ)
            for start in range(self.START_MHZ, self.END_MHZ, self.STEP_MHZ)
        ]
        self.txt_config_path = Path(__file__).with_name("monitor_points.txt")
        self.config_path = Path(__file__).with_name("monitor_points.json")
        self.realtime_target_path = (
            Path(__file__).resolve().parent.parent
            / "VHF_统一总控台_实时读取改进"
            / "rtl_iq_capture_windows"
            / "target_freqs_auto_group.json"
        )
        self.control_url = os.environ.get("VHF_CONTROL_URL", "http://192.168.99.170:8787").rstrip("/")
        self.control_token = os.environ.get("VHF_CONTROL_TOKEN", "")
        self.config_load_message = ""
        self.configs = self._build_initial_configs()
        self._load_config_file()
        self.selected_partition = 0
        self.selected_monitor_frequency = None
        self.monitor_states = {}
        self.partition_items = {}
        self.draft_points = []
        self.point_vars = []
        self.monitor_window_cards = []
        self.push_queue = queue.Queue()
        self.event_stream_running = False
        self.event_stream_generation = 0
        self.last_monitor_signature = ""
        self.last_band_signature = ""
        self.last_status_received_at = 0.0
        self.last_status_poll_at = 0.0
        self.last_realtime_log_line = ""
        self.last_realtime_log_at = 0.0
        self.last_alarm_table_refresh_at = 0.0
        self.status_request_inflight = False
        self.realtime_log_path = Path(__file__).with_name("logs") / "frequency_realtime.log"
        self.latest_realtime_status = None
        self.alarm_count_var = tk.StringVar(value="报警记录：0 条")
        self.alarm_records = []
        self.alarm_record_keys = set()
        self.alarm_rows = []
        self.artifact_lock = threading.Lock()
        self.alarm_download_inflight = set()
        self.alarm_downloaded = set()
        self.alarm_retry_after = {}
        self.spectrogram_worker_lock = threading.Lock()
        self.spectrogram_worker_proc = None
        self.spectrogram_viewer_proc = None
        self.remote_processes = {}
        self.active_capture = {"running": False}
        self.active_processing = {"running": False}
        self.auto_open_frequency_var = tk.BooleanVar(value=True)
        self.enable_realtime_stream_var = tk.BooleanVar(value=True)

        self._configure_style()
        self._build_layout()
        self._load_selected_partition()
        self._redraw_band()
        self._render_monitor_detail()
        self.after(200, self._drain_push_queue)
        self.after(1000, self._monitor_tick)
        self.after(300, self._start_event_stream)
        if self.config_load_message:
            self.status_label.configure(text=self.config_load_message)

    def _build_initial_configs(self):
        return {
            index: {"status": "unconfigured", "points": []}
            for index in range(len(self.partitions))
        }

    def _load_config_file(self):
        generated_from_txt = False
        try:
            generated_from_txt = self._generate_json_from_txt()
            if not self.config_path.exists():
                self.config_load_message = f"未找到 {self.config_path.name}，已使用空白配置"
                return False

            with self.config_path.open("r", encoding="utf-8") as config_file:
                data = json.load(config_file)
            self.configs = self._parse_config_data(data)
        except (OSError, ValueError, TypeError) as error:
            self.config_load_message = f"配置文件读取失败：{error}"
            return False

        enabled_count = sum(
            1
            for config in self.configs.values()
            for point in config["points"]
            if point["enabled"]
        )
        source_name = self.txt_config_path.name if generated_from_txt else self.config_path.name
        self.config_load_message = f"已从 {source_name} 加载 {enabled_count} 个启用监测频点"
        return True

    def _generate_json_from_txt(self):
        if not self.txt_config_path.exists():
            return False

        grouped_points = {index: [] for index in range(len(self.partitions))}
        seen_values = set()

        try:
            lines = self.txt_config_path.read_text(encoding="utf-8").splitlines()
        except OSError as error:
            raise ValueError(f"{self.txt_config_path.name} 读取失败：{error}") from error

        for line_number, line in enumerate(lines, start=1):
            frequency = self._parse_txt_frequency(line)
            if frequency is None:
                continue

            if frequency in seen_values:
                continue
            seen_values.add(frequency)

            index = self._partition_index_for_frequency(frequency)
            if index is None:
                raise ValueError(
                    f"{self.txt_config_path.name} 第 {line_number} 行频点 {frequency:.3f} MHz "
                    f"不在 {self.START_MHZ}-{self.END_MHZ} MHz 范围内"
                )
            grouped_points[index].append({"frequency": frequency, "enabled": True})

        partitions = []
        for index, points in grouped_points.items():
            if not points:
                continue
            start, end = self.partitions[index]
            partitions.append(
                {
                    "range": f"{start}-{end}",
                    "points": sorted(points, key=lambda point: point["frequency"]),
                }
            )

        data = {"partitions": partitions}
        try:
            self.config_path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as error:
            raise ValueError(f"{self.config_path.name} 写入失败：{error}") from error

        return True

    def _parse_txt_frequency(self, line):
        clean_line = line.split("#", 1)[0].strip()
        if not clean_line:
            return None

        clean_line = clean_line.replace("MHz", "").replace("mhz", "").strip()
        clean_line = clean_line.rstrip(",，;；")
        try:
            return round(float(clean_line), 3)
        except ValueError as error:
            raise ValueError(f"无法解析频点：{line.strip()}") from error

    def _partition_index_for_frequency(self, frequency):
        for index, (start, end) in enumerate(self.partitions):
            if start <= frequency < end:
                return index
        return None

    def _parse_config_data(self, data):
        configs = self._build_initial_configs()
        entries = self._extract_config_entries(data)

        for entry in entries:
            index = self._partition_index_from_entry(entry)
            if index is None:
                continue

            start, end = self.partitions[index]
            points = self._normalize_points(entry.get("points", []), start, end)
            status = entry.get("status")
            enabled_count = sum(1 for point in points if point["enabled"])
            if status not in self.STATUS_META:
                status = "configured" if enabled_count else "unconfigured"
            if enabled_count == 0:
                status = "unconfigured"

            configs[index] = {"status": status, "points": points}

        return configs

    def _extract_config_entries(self, data):
        if isinstance(data, list):
            return [entry for entry in data if isinstance(entry, dict)]

        if not isinstance(data, dict):
            raise ValueError("配置文件根节点必须是对象或数组")

        if isinstance(data.get("partitions"), list):
            return [entry for entry in data["partitions"] if isinstance(entry, dict)]

        bands = data.get("bands")
        if isinstance(bands, dict):
            return [
                {"range": band_range, "points": points}
                for band_range, points in bands.items()
            ]

        return [
            {"range": band_range, "points": points}
            for band_range, points in data.items()
            if isinstance(points, list)
        ]

    def _partition_index_from_entry(self, entry):
        if "partition" in entry:
            try:
                index = int(entry["partition"]) - 1
            except (TypeError, ValueError):
                return None
            return index if 0 <= index < len(self.partitions) else None

        band_range = str(entry.get("range", "")).replace("MHz", "").replace(" ", "")
        if "-" not in band_range:
            return None

        try:
            start_text, end_text = band_range.split("-", 1)
            start = float(start_text)
            end = float(end_text)
        except ValueError:
            return None

        for index, (partition_start, partition_end) in enumerate(self.partitions):
            if abs(start - partition_start) < 0.001 and abs(end - partition_end) < 0.001:
                return index
        return None

    def _normalize_points(self, raw_points, start, end):
        if not isinstance(raw_points, list):
            return []

        points_by_value = {}
        for raw_point in raw_points:
            value, enabled = self._parse_point(raw_point)
            if value is None or not start <= value < end:
                continue
            points_by_value[round(value, 3)] = {
                "value": round(value, 3),
                "enabled": enabled,
            }

        return sorted(points_by_value.values(), key=lambda point: point["value"])

    def _parse_point(self, raw_point):
        if isinstance(raw_point, (int, float)):
            return round(float(raw_point), 3), True

        if not isinstance(raw_point, dict):
            return None, True

        raw_value = raw_point.get("frequency", raw_point.get("value", raw_point.get("mhz")))
        try:
            value = round(float(raw_value), 3)
        except (TypeError, ValueError):
            return None, True
        return value, bool(raw_point.get("enabled", True))

    def _configure_style(self):
        self.option_add("*Font", ("Microsoft YaHei UI", 10))
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("App.TFrame", background="#f7f9fc")
        style.configure("Panel.TFrame", background="#ffffff")
        style.configure("Status.TFrame", background="#f1f5f9")
        style.configure("Header.TLabel", background="#f7f9fc", foreground="#111827")
        style.configure("Body.TLabel", background="#f7f9fc", foreground="#1f2937")
        style.configure("Panel.TLabel", background="#ffffff", foreground="#1f2937")
        style.configure("Status.TLabel", background="#f1f5f9", foreground="#334155")
        style.configure(
            "Primary.TButton",
            background="#1d6fd8",
            foreground="#ffffff",
            bordercolor="#1d6fd8",
            focusthickness=1,
            focuscolor="#1d6fd8",
            padding=(18, 8),
        )
        style.map("Primary.TButton", background=[("active", "#1557b0")])
        style.configure(
            "Danger.TButton",
            background="#ffffff",
            foreground="#dc2626",
            bordercolor="#ef4444",
            padding=(18, 8),
        )
        style.map("Danger.TButton", background=[("active", "#fee2e2")])
        style.configure("Ghost.TButton", padding=(18, 8))

    def _build_layout(self):
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        header = ttk.Frame(self, style="App.TFrame", padding=(28, 22, 28, 0))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(1, weight=1)

        icon = tk.Canvas(header, width=28, height=28, bg="#f7f9fc", highlightthickness=0)
        icon.grid(row=0, column=0, sticky="w", padx=(0, 12), pady=(0, 2))
        self._draw_wave_icon(icon)

        title = ttk.Label(
            header,
            text="VHF频段监测配置",
            style="Header.TLabel",
            font=("Microsoft YaHei UI", 25, "bold"),
        )
        title.grid(row=0, column=1, sticky="w")

        ttk.Checkbutton(
            header,
            text="点击分区自动打开频点详情",
            variable=self.auto_open_frequency_var,
        ).grid(row=0, column=2, sticky="e", padx=(0, 12))

        ttk.Checkbutton(
            header,
            text="启用实时窗口推送",
            variable=self.enable_realtime_stream_var,
            command=self._toggle_realtime_stream,
        ).grid(row=0, column=3, sticky="e", padx=(0, 12))

        ttk.Button(
            header,
            text="重新加载配置",
            style="Ghost.TButton",
            command=self._reload_config_from_file,
        ).grid(row=0, column=4, sticky="e")

        description = ttk.Label(
            header,
            text="点击下方 2 MHz 分区，为该范围选择一个或多个监测频点；也可从本地配置文件自动加载",
            style="Body.TLabel",
            font=("Microsoft YaHei UI", 12),
        )
        description.grid(row=1, column=0, columnspan=5, sticky="w", pady=(14, 18))

        content = ttk.Frame(self, style="App.TFrame", padding=(22, 0, 22, 22))
        content.grid(row=1, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.columnconfigure(1, weight=0)
        content.rowconfigure(0, weight=1)

        left_panel = tk.Frame(
            content,
            bg="#ffffff",
            highlightbackground="#cbd5e1",
            highlightthickness=1,
            bd=0,
        )
        left_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 22))
        left_panel.columnconfigure(0, weight=1)
        left_panel.rowconfigure(1, weight=1)

        left_title = tk.Label(
            left_panel,
            text="VHF频段总览（118-136 MHz）",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 17, "bold"),
        )
        left_title.grid(row=0, column=0, sticky="w", padx=22, pady=(22, 18))

        self.band_canvas = tk.Canvas(
            left_panel,
            height=330,
            bg="#ffffff",
            highlightthickness=0,
        )
        self.band_canvas.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 10))
        self.band_canvas.bind("<Configure>", self._redraw_band)
        self.band_canvas.bind("<Button-1>", self._handle_band_click)
        self.band_canvas.bind("<Motion>", self._handle_band_motion)
        self.band_canvas.bind("<Leave>", lambda _event: self.band_canvas.configure(cursor=""))

        legend = ttk.Frame(left_panel, style="Panel.TFrame", padding=(20, 12, 20, 16))
        legend.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 18))
        self._build_legend(legend)

        self.monitor_panel = tk.Frame(
            left_panel,
            bg="#ffffff",
            highlightbackground="#cbd5e1",
            highlightthickness=1,
            bd=0,
        )
        self.monitor_panel.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 18))
        self.monitor_panel.columnconfigure(0, weight=1)
        self._build_monitor_detail()
        self.monitor_panel.grid_remove()

        self.config_panel = tk.Frame(
            content,
            width=360,
            bg="#ffffff",
            highlightbackground="#cbd5e1",
            highlightthickness=1,
            bd=0,
        )
        self.config_panel.grid(row=0, column=1, sticky="ns")
        self.config_panel.grid_propagate(False)
        self.config_panel.columnconfigure(0, weight=1)
        self._build_config_panel()

        footer = ttk.Frame(self, style="Status.TFrame", padding=(26, 12, 26, 12))
        footer.grid(row=2, column=0, sticky="ew")
        footer.columnconfigure(1, weight=1)

        self.status_label = ttk.Label(
            footer,
            text="就绪",
            style="Status.TLabel",
            font=("Microsoft YaHei UI", 10),
        )
        self.status_label.grid(row=0, column=0, sticky="w")

        self.system_label = ttk.Label(
            footer,
            text="●  系统状态：正常",
            style="Status.TLabel",
            font=("Microsoft YaHei UI", 10),
        )
        self.system_label.grid(row=0, column=2, sticky="e")

    def _build_legend(self, parent):
        tk.Label(
            parent,
            text="状态说明：",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=(0, 22))

        entries = [
            ("unconfigured", "灰色：未配置"),
            ("configured", "蓝色：已配置"),
            ("monitoring", "绿色：监测中"),
            ("signal", "橙色：检测到信号"),
            ("alarm", "红色：报警"),
        ]
        for column, (status, text) in enumerate(entries, start=1):
            meta = self.STATUS_META[status]
            swatch = tk.Label(parent, text="", width=2, bg=meta["badge"])
            swatch.grid(row=0, column=column * 2 - 1, sticky="w", padx=(0, 8))
            tk.Label(
                parent,
                text=text,
                bg="#ffffff",
                fg="#111827",
                font=("Microsoft YaHei UI", 10),
            ).grid(row=0, column=column * 2, sticky="w", padx=(0, 28))

    def _build_monitor_detail(self):
        for child in self.monitor_panel.winfo_children():
            child.destroy()

        header = tk.Frame(self.monitor_panel, bg="#ffffff")
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 8))
        header.columnconfigure(0, weight=1)

        self.monitor_title = tk.Label(
            header,
            text="频点监测详情",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 14, "bold"),
        )
        self.monitor_title.grid(row=0, column=0, sticky="w")

        metrics = tk.Frame(self.monitor_panel, bg="#ffffff")
        metrics.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 12))
        for column in range(4):
            metrics.columnconfigure(column, weight=1)

        self.sample_label = self._build_metric_label(metrics, 0)
        self.window_split_label = self._build_metric_label(metrics, 1)
        self.current_window_label = self._build_metric_label(metrics, 2)
        self.alarm_rule_label = self._build_metric_label(metrics, 3)

        body = tk.Frame(self.monitor_panel, bg="#ffffff")
        body.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 14))
        body.columnconfigure(0, weight=1)

        window_area = tk.Frame(body, bg="#ffffff")
        window_area.grid(row=0, column=0, sticky="ew", padx=(0, 12))
        for column in range(self._window_count()):
            window_area.columnconfigure(column, weight=1)

        self.monitor_window_cards.clear()
        for index in range(self._window_count()):
            card = tk.Frame(
                window_area,
                bg="#f8fafc",
                highlightbackground="#cbd5e1",
                highlightthickness=1,
                bd=0,
            )
            card.grid(row=0, column=index, sticky="ew", padx=(0 if index == 0 else 4, 0))
            title = tk.Label(
                card,
                text=f"W{index + 1}",
                bg="#f8fafc",
                fg="#111827",
                font=("Microsoft YaHei UI", 10, "bold"),
            )
            title.grid(row=0, column=0, pady=(12, 4), padx=12)
            result = tk.Label(
                card,
                text="未开始",
                bg="#f8fafc",
                fg="#475569",
                font=("Microsoft YaHei UI", 10),
            )
            result.grid(row=1, column=0, pady=(0, 12), padx=12)
            self.monitor_window_cards.append({"frame": card, "title": title, "result": result})

        summary = tk.Frame(body, bg="#ffffff", highlightbackground="#cbd5e1", highlightthickness=1)
        summary.grid(row=0, column=1, sticky="nsew", padx=(0, 12))
        self.bad_count_label = tk.Label(
            summary,
            text="Bad窗口：-",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 10),
            width=14,
            anchor="w",
        )
        self.bad_count_label.grid(row=0, column=0, sticky="w", padx=16, pady=(14, 6))
        self.bad_run_label = tk.Label(
            summary,
            text="当前轮次Bad：-",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 10),
            width=14,
            anchor="w",
        )
        self.bad_run_label.grid(row=1, column=0, sticky="w", padx=16, pady=6)
        self.alarm_state_label = tk.Label(
            summary,
            text="未监测",
            bg="#ffffff",
            fg="#64748b",
            font=("Microsoft YaHei UI", 16, "bold"),
            width=10,
        )
        self.alarm_state_label.grid(row=2, column=0, sticky="ew", padx=16, pady=(8, 14))

        log_box = tk.Frame(body, bg="#ffffff", highlightbackground="#cbd5e1", highlightthickness=1)
        log_box.grid(row=0, column=2, sticky="nsew")
        tk.Label(
            log_box,
            text="事件日志",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(10, 4))
        self.event_labels = []
        for row in range(4):
            label = tk.Label(
                log_box,
                text="-",
                bg="#ffffff",
                fg="#475569",
                font=("Microsoft YaHei UI", 9),
                width=22,
                anchor="w",
            )
            label.grid(row=row + 1, column=0, sticky="w", padx=14, pady=2)
            self.event_labels.append(label)

        legend = tk.Frame(self.monitor_panel, bg="#ffffff")
        legend.grid(row=3, column=0, sticky="w", padx=18, pady=(0, 14))
        self._build_window_legend(legend)

    def _build_metric_label(self, parent, column):
        label = tk.Label(
            parent,
            text="-",
            bg="#f8fafc",
            fg="#111827",
            font=("Microsoft YaHei UI", 9),
            highlightbackground="#cbd5e1",
            highlightthickness=1,
            padx=12,
            pady=5,
        )
        label.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else 10, 0))
        return label

    def _build_window_legend(self, parent):
        entries = [
            ("#dcfce7", "正常"),
            ("#fee2e2", "异常 / Bad"),
            ("#ffedd5", "当前检测"),
            ("#f1f5f9", "未开始"),
        ]
        for column, (color, text) in enumerate(entries):
            tk.Label(parent, text="", width=2, bg=color, highlightbackground="#cbd5e1", highlightthickness=1).grid(
                row=0, column=column * 2, sticky="w", padx=(0 if column == 0 else 20, 8)
            )
            tk.Label(
                parent,
                text=text,
                bg="#ffffff",
                fg="#334155",
                font=("Microsoft YaHei UI", 9),
            ).grid(row=0, column=column * 2 + 1, sticky="w")

    def _build_config_panel(self):
        for child in self.config_panel.winfo_children():
            child.destroy()

        start, end = self.partitions[self.selected_partition]
        title = tk.Label(
            self.config_panel,
            text=f"配置 {start}-{end} MHz",
            bg="#ffffff",
            fg="#1d6fd8",
            font=("Microsoft YaHei UI", 16, "bold"),
        )
        title.grid(row=0, column=0, sticky="w", padx=24, pady=(24, 10))

        hint = tk.Label(
            self.config_panel,
            text="在该分区内选择一个或多个需要监测的频点",
            bg="#ffffff",
            fg="#475569",
            font=("Microsoft YaHei UI", 10),
            wraplength=300,
            justify="left",
        )
        hint.grid(row=1, column=0, sticky="w", padx=24)

        add_area = tk.Frame(self.config_panel, bg="#ffffff")
        add_area.grid(row=2, column=0, sticky="ew", padx=24, pady=(28, 18))
        add_area.columnconfigure(0, weight=1)

        tk.Label(
            add_area,
            text="新增频点",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))

        self.frequency_var = tk.StringVar(value=f"{start + 0.100:.3f}")
        frequency_input = ttk.Spinbox(
            add_area,
            from_=start,
            to=end - 0.025,
            increment=0.025,
            textvariable=self.frequency_var,
            width=10,
            format="%.3f",
        )
        frequency_input.grid(row=1, column=0, sticky="ew")

        tk.Label(
            add_area,
            text="MHz",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 10),
        ).grid(row=1, column=1, sticky="w", padx=(8, 14))

        ttk.Button(
            add_area,
            text="添加",
            style="Primary.TButton",
            command=self._add_frequency,
        ).grid(row=1, column=2, sticky="e")

        ttk.Separator(self.config_panel, orient="horizontal").grid(
            row=3, column=0, sticky="ew", padx=24, pady=(4, 18)
        )

        list_header = tk.Label(
            self.config_panel,
            text="频点列表（勾选启用）",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        list_header.grid(row=4, column=0, sticky="w", padx=24, pady=(0, 8))

        self.point_list = tk.Frame(
            self.config_panel,
            bg="#ffffff",
            highlightbackground="#cbd5e1",
            highlightthickness=1,
        )
        self.point_list.grid(row=5, column=0, sticky="ew", padx=24)
        self.point_list.columnconfigure(0, weight=1)

        self.count_label = tk.Label(
            self.config_panel,
            text="",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 10),
        )
        self.count_label.grid(row=6, column=0, sticky="w", padx=24, pady=(18, 0))

        actions = tk.Frame(self.config_panel, bg="#ffffff")
        actions.grid(row=7, column=0, sticky="ew", padx=24, pady=(26, 0))
        for column in range(3):
            actions.columnconfigure(column, weight=1, uniform="actions")

        ttk.Button(
            actions,
            text="清空",
            style="Danger.TButton",
            command=self._clear_points,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))

        ttk.Button(
            actions,
            text="保存",
            style="Primary.TButton",
            command=self._save_selected_partition,
        ).grid(row=0, column=1, sticky="ew", padx=6)

        ttk.Button(
            actions,
            text="取消",
            style="Ghost.TButton",
            command=self._load_selected_partition,
        ).grid(row=0, column=2, sticky="ew", padx=(6, 0))

        ttk.Separator(self.config_panel, orient="horizontal").grid(
            row=8, column=0, sticky="ew", padx=24, pady=(24, 18)
        )
        self._build_alarm_info_panel(row=9)

    def _build_alarm_info_panel(self, row):
        panel = tk.Frame(self.config_panel, bg="#ffffff")
        panel.grid(row=row, column=0, sticky="ew", padx=24)
        panel.columnconfigure(0, weight=1)

        header = tk.Frame(panel, bg="#ffffff")
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(1, weight=1)

        tk.Label(
            header,
            text="报警记录",
            bg="#ffffff",
            fg="#dc2626",
            font=("Microsoft YaHei UI", 13, "bold"),
        ).grid(row=0, column=0, sticky="w")

        ttk.Button(
            header,
            text="刷新",
            width=5,
            command=lambda: self._refresh_alarm_records_table(force=True),
        ).grid(row=0, column=2, sticky="e", padx=(8, 0))

        ttk.Button(
            header,
            text="打开详情",
            width=8,
            command=self._open_selected_alarm_detail,
        ).grid(row=0, column=3, sticky="e", padx=(8, 0))

        self.alarm_summary_label = tk.Label(
            panel,
            textvariable=self.alarm_count_var,
            bg="#ffffff",
            fg="#475569",
            font=("Microsoft YaHei UI", 10),
            anchor="w",
        )
        self.alarm_summary_label.grid(row=1, column=0, sticky="ew", pady=(8, 10))

        table_frame = tk.Frame(panel, bg="#ffffff", highlightbackground="#cbd5e1", highlightthickness=1)
        table_frame.grid(row=2, column=0, sticky="ew")
        table_frame.columnconfigure(0, weight=1)

        self.alarm_tree = ttk.Treeview(
            table_frame,
            columns=("time", "frequency", "probability", "status"),
            show="headings",
            selectmode="browse",
            height=7,
        )
        self.alarm_tree.heading("time", text="时间")
        self.alarm_tree.heading("frequency", text="频点")
        self.alarm_tree.heading("probability", text="概率")
        self.alarm_tree.heading("status", text="状态")
        self.alarm_tree.column("time", width=112, anchor="center", stretch=False)
        self.alarm_tree.column("frequency", width=92, anchor="center", stretch=False)
        self.alarm_tree.column("probability", width=58, anchor="center", stretch=False)
        self.alarm_tree.column("status", width=96, anchor="center", stretch=False)
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.alarm_tree.yview)
        self.alarm_tree.configure(yscrollcommand=scrollbar.set)
        self.alarm_tree.grid(row=0, column=0, sticky="ew", padx=(8, 0), pady=8)
        scrollbar.grid(row=0, column=1, sticky="ns", padx=(0, 8), pady=8)
        self.alarm_tree.bind("<Double-1>", lambda _event: self._open_selected_alarm_detail())
        self._refresh_alarm_records_table(force=True)

    def _update_alarm_info_from_status(self, status, frequencies):
        alarm_count = 0
        pending_count = 0
        for item in frequencies.values():
            if not isinstance(item, dict):
                continue
            decision = str(item.get("decision", "") or "").upper()
            is_alarm = decision == "ALARM" or bool(item.get("triggered"))
            is_pending = decision == "PENDING_BAD"
            if not is_alarm and not is_pending:
                continue
            if is_alarm:
                alarm_count += 1
            else:
                pending_count += 1

            windows = item.get("windows", [])
            if not isinstance(windows, list):
                windows = []
            latest = windows[-1] if windows and isinstance(windows[-1], dict) else {}
            try:
                mhz = float(item.get("frequency_mhz", 0.0))
            except (TypeError, ValueError):
                mhz = 0.0
            try:
                max_prob = max(float(window.get("max_prob", 0.0) or 0.0) for window in windows if isinstance(window, dict))
            except (TypeError, ValueError):
                max_prob = float(latest.get("max_prob", 0.0) or 0.0) if isinstance(latest, dict) else 0.0
            segment = latest.get("segment_index", "-") if isinstance(latest, dict) else "-"
            record_key = (
                f"freq:{int(round(mhz * 1_000_000))}:"
                f"{latest.get('round_key', latest.get('iq_file', '')) if isinstance(latest, dict) else ''}:"
                f"{decision}:{segment}"
            )
            if record_key in self.alarm_record_keys:
                continue
            self.alarm_record_keys.add(record_key)
            self.alarm_records.insert(
                0,
                {
                    "_key": record_key,
                    "kind": "报警" if is_alarm else "预警",
                    "time": time.strftime("%H:%M:%S"),
                    "frequency": f"{mhz:.3f} MHz" if mhz > 0 else "未知频点",
                    "detail": f"W{segment} p={max_prob:.2f}",
                    "alarm": is_alarm,
                },
            )

        artifact = status.get("latest_alarm_artifact", {}) if isinstance(status, dict) else {}
        if isinstance(artifact, dict) and artifact.get("event_id"):
            event_id = str(artifact.get("event_id", ""))
            record_key = f"artifact:{event_id}"
            if record_key not in self.alarm_record_keys:
                self.alarm_record_keys.add(record_key)
                event_dir = self.LOCAL_ALARM_ARTIFACT_DIR / event_id
                if (event_dir / "spectrogram.npz").is_file():
                    detail_text = "时频图已就绪"
                elif event_id in self.alarm_download_inflight:
                    detail_text = "后台生成中"
                else:
                    detail_text = "等待后台回传"
                self.alarm_records.insert(
                    0,
                    {
                        "_key": record_key,
                        "event_id": event_id,
                        "kind": "回传",
                        "time": time.strftime("%H:%M:%S"),
                        "frequency": str(artifact.get("iq_file", "报警IQ"))[:28],
                        "detail": detail_text,
                        "alarm": True,
                    },
                )

        del self.alarm_records[30:]
        self.alarm_record_keys = {str(item.get("_key", "")) for item in self.alarm_records}
        self._render_alarm_info(alarm_count=alarm_count, pending_count=pending_count)
        self._refresh_alarm_records_table()

    def _render_alarm_info(self, alarm_count=0, pending_count=0):
        if not hasattr(self, "alarm_summary_label"):
            return
        if alarm_count:
            self.alarm_count_var.set(f"当前报警 {alarm_count} 个频点")
            self.alarm_summary_label.configure(fg="#dc2626")
        elif pending_count:
            self.alarm_count_var.set(f"当前预警 {pending_count} 个频点")
            self.alarm_summary_label.configure(fg="#f97316")
        else:
            count = len(self.alarm_tree.get_children()) if hasattr(self, "alarm_tree") else 0
            self.alarm_count_var.set(f"报警记录：{count} 条")
            self.alarm_summary_label.configure(fg="#475569")

    def _refresh_alarm_records_table(self, force=False):
        if not hasattr(self, "alarm_tree"):
            return
        now = time.monotonic()
        if not force and now - self.last_alarm_table_refresh_at < 3.0:
            return
        self.last_alarm_table_refresh_at = now
        records = []
        for manifest_path in self.LOCAL_ALARM_ARTIFACT_DIR.glob("*/manifest.json"):
            try:
                if not (manifest_path.parent / "spectrogram.npz").is_file():
                    continue
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                event_id = str(manifest.get("event_id") or manifest_path.parent.name)
                context = manifest.get("context", {})
                if not isinstance(context, dict):
                    context = {}
                epoch = float(context.get("event_time_epoch") or manifest_path.stat().st_mtime)
                event_time = time.strftime("%m-%d %H:%M:%S", time.localtime(epoch))
                channels = context.get("alarm_channels", [])
                if not isinstance(channels, list):
                    channels = []
                frequencies = []
                probabilities = []
                for channel in channels:
                    if not isinstance(channel, dict):
                        continue
                    try:
                        frequencies.append(f"{float(channel.get('frequency_hz')) / 1_000_000.0:.3f}")
                    except (TypeError, ValueError):
                        pass
                    try:
                        probabilities.append(float(channel.get("max_prob")))
                    except (TypeError, ValueError):
                        pass
                frequency_text = ", ".join(frequencies) or "未知"
                probability_text = f"{max(probabilities):.2f}" if probabilities else "-"
                event_type = "测试" if context.get("test_only") else "报警"
                status = f"{event_type}/可打开"
                records.append((epoch, event_id, event_time, frequency_text, probability_text, status))
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
        records.sort(key=lambda item: item[0], reverse=True)
        selected = set(self.alarm_tree.selection())
        self.alarm_tree.delete(*self.alarm_tree.get_children())
        for _epoch, event_id, event_time, frequency, probability, status in records[:200]:
            self.alarm_tree.insert("", "end", iid=event_id, values=(event_time, frequency, probability, status))
        for item in selected:
            if self.alarm_tree.exists(item):
                self.alarm_tree.selection_set(item)
                break
        if not self.alarm_tree.selection() and self.alarm_tree.get_children():
            self.alarm_tree.selection_set(self.alarm_tree.get_children()[0])
        if "当前报警" not in self.alarm_count_var.get() and "当前预警" not in self.alarm_count_var.get():
            self.alarm_count_var.set(f"报警记录：{len(records)} 条")

    def _open_selected_alarm_detail(self):
        if not hasattr(self, "alarm_tree"):
            return
        selection = self.alarm_tree.selection()
        if not selection:
            children = self.alarm_tree.get_children()
            if not children:
                messagebox.showinfo("暂无报警记录", "还没有收到报警记录。", parent=self)
                return
            selection = (children[0],)
            self.alarm_tree.selection_set(selection[0])
        event_id = str(selection[0])
        if not event_id:
            messagebox.showinfo("详情未就绪", "这条记录还没有报警 IQ 回传文件。", parent=self)
            return
        event_dir = self.LOCAL_ALARM_ARTIFACT_DIR / event_id
        npz_path = event_dir / "spectrogram.npz"
        if npz_path.is_file():
            self._open_spectrogram(npz_path)
            return
        self._refresh_alarm_records_table(force=True)
        messagebox.showinfo("时频图未就绪", "这条记录的时频图还没生成好，已刷新报警记录。", parent=self)

    def _maybe_schedule_alarm_artifact(self, status):
        info = status.get("latest_alarm_artifact") if isinstance(status, dict) else None
        if not isinstance(info, dict) or not info.get("ready"):
            return
        event_id = str(info.get("event_id", "") or "").strip()
        if not event_id or Path(event_id).name != event_id:
            return
        self._schedule_alarm_artifact(event_id, open_when_ready=False)

    def _schedule_alarm_artifact(self, event_id, open_when_ready=False):
        event_dir = self.LOCAL_ALARM_ARTIFACT_DIR / event_id
        local_manifest = event_dir / "manifest.json"
        local_spectrogram = event_dir / "spectrogram.npz"
        now = time.time()
        with self.artifact_lock:
            if event_id in self.alarm_download_inflight:
                return False
            if now < self.alarm_retry_after.get(event_id, 0.0):
                return False
            if local_manifest.is_file() and local_spectrogram.is_file():
                self.alarm_downloaded.add(event_id)
                self.after(0, lambda event_id=event_id: self._mark_alarm_record_ready(event_id))
                return False
            self.alarm_download_inflight.add(event_id)
        self.after(0, lambda event_id=event_id: self._mark_alarm_record_building(event_id))
        threading.Thread(
            target=self._prepare_alarm_detail_worker,
            args=(event_id, open_when_ready),
            daemon=True,
        ).start()
        return True

    def _prepare_alarm_detail_worker(self, event_id, open_when_ready=False):
        try:
            event_dir = self.LOCAL_ALARM_ARTIFACT_DIR / event_id
            manifest_path = event_dir / "manifest.json"
            if manifest_path.is_file():
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            else:
                payload = self._request_json(f"/api/alarm-artifacts/{event_id}", timeout=15)
                manifest = payload.get("artifact", {}) if isinstance(payload, dict) else {}
                if not isinstance(manifest, dict):
                    raise RuntimeError("报警详情返回格式不正确")
                event_dir.mkdir(parents=True, exist_ok=True)
                manifest_path.write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )

            iq_name = str(manifest.get("iq_file", ""))
            if not iq_name or Path(iq_name).name != iq_name:
                raise RuntimeError("报警 IQ 文件名无效")
            iq_path = event_dir / iq_name
            if not iq_path.is_file():
                iq_part = event_dir / (iq_name + ".part")
                bytes_written = self._download_remote_file(
                    f"/api/alarm-artifacts/{event_id}/download",
                    iq_part,
                )
                expected_size = int(manifest.get("iq_size_bytes", 0) or 0)
                if expected_size and bytes_written != expected_size:
                    raise RuntimeError(f"IQ 大小不一致：{bytes_written} != {expected_size}")
                expected_sha256 = str(manifest.get("iq_sha256", ""))
                if expected_sha256 and self._file_sha256(iq_part) != expected_sha256:
                    raise RuntimeError("IQ SHA256 校验失败")
                iq_part.replace(iq_path)

            metadata_name = str(manifest.get("metadata_file", ""))
            if not metadata_name:
                metadata_name = str(manifest.get("metadata_json", ""))
            if not metadata_name or Path(metadata_name).name != metadata_name:
                raise RuntimeError("报警元数据文件名无效")
            metadata_path = event_dir / metadata_name
            if not metadata_path.is_file():
                metadata_part = event_dir / (metadata_name + ".part")
                self._download_remote_file(
                    f"/api/alarm-artifacts/{event_id}/metadata",
                    metadata_part,
                )
                metadata_part.replace(metadata_path)

            npz_path = event_dir / "spectrogram.npz"
            if not npz_path.is_file():
                self._generate_spectrogram(event_dir, iq_path, metadata_path, manifest)
            with self.artifact_lock:
                self.alarm_downloaded.add(event_id)
                self.alarm_retry_after.pop(event_id, None)
            self.after(0, lambda event_id=event_id: self._mark_alarm_record_ready(event_id))
            if open_when_ready:
                self.after(0, lambda path=npz_path: self._open_spectrogram(path))
                self.after(0, lambda: self.status_label.configure(text="报警详情已打开。"))
            else:
                self.after(0, lambda: self.status_label.configure(text="报警时频图已后台就绪。"))
        except Exception as error:
            with self.artifact_lock:
                self.alarm_retry_after[event_id] = time.time() + 10.0
            self.after(0, lambda event_id=event_id: self._mark_alarm_record_failed(event_id))
            if open_when_ready:
                self.after(0, lambda error=error: messagebox.showerror("打开报警详情失败", str(error), parent=self))
                self.after(0, lambda: self.status_label.configure(text="报警详情打开失败。"))
            else:
                self._write_realtime_log(f"报警时频图后台生成失败 {event_id}: {error}")
        finally:
            with self.artifact_lock:
                self.alarm_download_inflight.discard(event_id)

    def _mark_alarm_record_building(self, event_id):
        self._update_alarm_record_detail(event_id, "后台生成中")

    def _mark_alarm_record_ready(self, event_id):
        self._update_alarm_record_detail(event_id, "时频图已就绪")

    def _mark_alarm_record_failed(self, event_id):
        self._update_alarm_record_detail(event_id, "生成失败，稍后重试")

    def _update_alarm_record_detail(self, event_id, detail):
        changed = False
        for record in self.alarm_records:
            if record.get("event_id") == event_id:
                record["detail"] = detail
                changed = True
        if changed:
            self._render_alarm_info()

    @staticmethod
    def _file_sha256(path):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _download_remote_file(self, path, destination):
        headers = {"Accept": "application/octet-stream"}
        if self.control_token:
            headers["X-Control-Token"] = self.control_token
        req = request.Request(self.control_url + path, headers=headers, method="GET")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with request.urlopen(req, timeout=30) as response, destination.open("wb") as stream:
            total = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                stream.write(chunk)
                total += len(chunk)
        return total

    def _generate_spectrogram(self, event_dir, iq_path, metadata_path, manifest):
        worker = self.UNIVERSAL_ANALYZER_DIR / "alarm_spectrogram_worker.py"
        if not worker.is_file():
            raise RuntimeError(f"找不到时频图处理器：{worker}")
        python_exe = self.UNIVERSAL_ANALYZER_PYTHON if self.UNIVERSAL_ANALYZER_PYTHON.is_file() else Path(sys.executable)
        target_frequency_hz = self._artifact_target_frequency_hz(manifest)
        building = event_dir / "spectrogram.building.npz"
        output = event_dir / "spectrogram.npz"
        work_dir = self.SPECTROGRAM_WORK_DIR / event_dir.name
        work_dir.mkdir(parents=True, exist_ok=True)
        work_iq = work_dir / iq_path.name
        work_metadata = work_dir / metadata_path.name
        work_output = work_dir / "spectrogram.npz"
        try:
            for path in (work_iq, work_metadata, work_output, building):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
            try:
                work_iq.hardlink_to(iq_path)
            except (AttributeError, OSError):
                shutil.copy2(iq_path, work_iq)
            shutil.copy2(metadata_path, work_metadata)
            with self.spectrogram_worker_lock:
                proc = self._ensure_spectrogram_worker_locked(python_exe, worker)
                if proc.stdin is None or proc.stdout is None:
                    raise RuntimeError("时频图常驻处理器管道不可用")
                proc.stdin.write(json.dumps({
                    "iq": str(work_iq),
                    "metadata": str(work_metadata),
                    "output": str(work_output),
                    "target_frequency_hz": target_frequency_hz,
                    "display_bandwidth_hz": self.ALARM_SPECTROGRAM_BANDWIDTH_HZ,
                    "processing_mode": "narrow",
                    "narrow_sample_rate_hz": 128_000.0,
                    "narrow_fft_size": self.ALARM_SPECTROGRAM_FFT_SIZE,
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

    @staticmethod
    def _artifact_target_frequency_hz(manifest):
        context = manifest.get("context", {}) if isinstance(manifest, dict) else {}
        channels = context.get("alarm_channels", []) if isinstance(context, dict) else []
        if isinstance(channels, list) and channels and isinstance(channels[0], dict):
            try:
                return float(channels[0].get("frequency_hz", 0.0) or 0.0)
            except (TypeError, ValueError):
                return 0.0
        return 0.0

    def _open_spectrogram(self, npz_path):
        viewer = self.UNIVERSAL_ANALYZER_DIR / "alarm_spectrogram_viewer.py"
        if not viewer.is_file():
            messagebox.showerror("打开失败", f"找不到时频图查看器：{viewer}", parent=self)
            return
        python_exe = self.UNIVERSAL_ANALYZER_PYTHON if self.UNIVERSAL_ANALYZER_PYTHON.is_file() else Path(sys.executable)
        if self.spectrogram_viewer_proc is not None and self.spectrogram_viewer_proc.poll() is None:
            self.spectrogram_viewer_proc.terminate()
        try:
            self.spectrogram_viewer_proc = subprocess.Popen(
                [str(python_exe), str(viewer), "--npz", str(npz_path)],
                cwd=str(self.UNIVERSAL_ANALYZER_DIR),
            )
        except Exception as error:
            messagebox.showerror("打开失败", f"时频图查看器启动失败：\n{error}", parent=self)

    def _ensure_spectrogram_worker_locked(self, python_exe, worker):
        proc = self.spectrogram_worker_proc
        if proc is not None and proc.poll() is None:
            return proc
        self.spectrogram_worker_proc = subprocess.Popen(
            [str(python_exe), str(worker), "--server"],
            cwd=str(self.UNIVERSAL_ANALYZER_DIR),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        return self.spectrogram_worker_proc

    def _warmup_spectrogram_worker(self):
        worker = self.UNIVERSAL_ANALYZER_DIR / "alarm_spectrogram_worker.py"
        if not worker.is_file():
            return
        python_exe = self.UNIVERSAL_ANALYZER_PYTHON if self.UNIVERSAL_ANALYZER_PYTHON.is_file() else Path(sys.executable)

        def run():
            try:
                with self.spectrogram_worker_lock:
                    self._ensure_spectrogram_worker_locked(python_exe, worker)
                self._write_realtime_log("时频图常驻处理器已预热")
            except Exception as error:
                self._write_realtime_log(f"时频图常驻处理器预热失败: {error}")

        threading.Thread(target=run, daemon=True).start()

    def _on_close(self):
        self.event_stream_generation += 1
        self.event_stream_running = False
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

    def _draw_wave_icon(self, canvas):
        canvas.create_rectangle(2, 2, 26, 26, fill="#2b78d6", outline="#2b78d6")
        canvas.create_line(
            6,
            15,
            10,
            15,
            13,
            8,
            16,
            20,
            19,
            12,
            23,
            12,
            fill="#ffffff",
            width=2,
            smooth=True,
        )

    def _redraw_band(self, _event=None):
        if not hasattr(self, "band_canvas"):
            return

        canvas = self.band_canvas
        canvas.delete("all")
        self.partition_items.clear()

        width = max(canvas.winfo_width(), 920)
        height = max(canvas.winfo_height(), 420)
        margin_x = 18
        top = 6
        card_bottom = height - 78
        axis_y = height - 52
        left = margin_x
        right = width - margin_x
        partition_count = len(self.partitions)
        partition_width = (right - left) / partition_count

        canvas.create_rectangle(
            left,
            top,
            right,
            card_bottom,
            outline="#cbd5e1",
            fill="#ffffff",
            width=1,
        )

        for index, (start, end) in enumerate(self.partitions):
            x0 = left + index * partition_width
            x1 = left + (index + 1) * partition_width
            config = self.configs[index]
            meta = self.STATUS_META[config["status"]]
            is_selected = self.selected_partition == index
            outline = "#1d6fd8" if is_selected else "#cbd5e1"
            width_px = 2.2 if is_selected else 1
            tag = f"partition_{index}"

            canvas.create_rectangle(
                x0,
                top,
                x1,
                card_bottom,
                fill=meta["fill"],
                outline=outline,
                width=width_px,
                tags=(tag, "partition"),
            )

            badge_x = (x0 + x1) / 2
            canvas.create_oval(
                badge_x - 13,
                top + 20,
                badge_x + 13,
                top + 46,
                fill=meta["badge"],
                outline=meta["badge"],
                tags=(tag, "partition"),
            )
            canvas.create_text(
                badge_x,
                top + 33,
                text=str(index + 1),
                fill="#ffffff",
                font=("Microsoft YaHei UI", 10, "bold"),
                tags=(tag, "partition"),
            )

            canvas.create_text(
                badge_x,
                top + 88,
                text=f"{start}-{end}\nMHz",
                fill="#111827",
                font=("Microsoft YaHei UI", 12, "bold"),
                justify="center",
                tags=(tag, "partition"),
            )

            badge_w = min(80, partition_width - 22)
            canvas.create_rectangle(
                badge_x - badge_w / 2,
                top + 128,
                badge_x + badge_w / 2,
                top + 158,
                fill=meta["badge"],
                outline=meta["badge"],
                tags=(tag, "partition"),
            )
            canvas.create_text(
                badge_x,
                top + 143,
                text=meta["label"],
                fill="#ffffff",
                font=("Microsoft YaHei UI", 10, "bold"),
                tags=(tag, "partition"),
            )

            enabled_points = [point for point in config["points"] if point["enabled"]]
            canvas.create_text(
                badge_x,
                top + 188,
                text=f"已选 {len(enabled_points)} 个频点",
                fill="#334155",
                font=("Microsoft YaHei UI", 9),
                tags=(tag, "partition"),
            )

            preview = enabled_points[:3]
            if not preview:
                canvas.create_text(
                    badge_x,
                    top + 236,
                    text="-",
                    fill="#64748b",
                    font=("Microsoft YaHei UI", 12),
                    tags=(tag, "partition"),
                )
            for preview_index, point in enumerate(preview):
                y = top + 226 + preview_index * 25
                canvas.create_text(
                    x0 + 17,
                    y,
                    text="•",
                    anchor="w",
                    fill=meta["bullet"],
                    font=("Microsoft YaHei UI", 12, "bold"),
                    tags=(tag, "partition"),
                )
                canvas.create_text(
                    x0 + 31,
                    y,
                    text=f"{point['value']:.3f} MHz",
                    anchor="w",
                    fill="#334155",
                    font=("Microsoft YaHei UI", 8),
                    tags=(tag, "partition"),
                )
            if len(enabled_points) > 3:
                canvas.create_text(
                    badge_x,
                    top + 304,
                    text="...",
                    fill="#64748b",
                    font=("Microsoft YaHei UI", 10),
                    tags=(tag, "partition"),
                )

            self.partition_items[index] = (x0, top, x1, card_bottom)

        self._draw_axis(canvas, left, right, axis_y, partition_width)

    def _draw_axis(self, canvas, left, right, axis_y, partition_width):
        canvas.create_line(left, axis_y, right, axis_y, fill="#334155", width=1)
        for index, frequency in enumerate(range(self.START_MHZ, self.END_MHZ + 1, self.STEP_MHZ)):
            x = left + index * partition_width
            if index == len(self.partitions):
                x = right
            canvas.create_line(x, axis_y - 7, x, axis_y + 7, fill="#334155", width=1)
            label = f"{frequency} MHz" if frequency in (self.START_MHZ, self.END_MHZ) else str(frequency)
            anchor = "w" if frequency == self.START_MHZ else "e" if frequency == self.END_MHZ else "center"
            canvas.create_text(
                x,
                axis_y + 24,
                text=label,
                fill="#111827",
                font=("Microsoft YaHei UI", 9),
                anchor=anchor,
            )
        canvas.create_text(
            (left + right) / 2,
            axis_y + 54,
            text="每个分区宽度：2 MHz",
            fill="#64748b",
            font=("Microsoft YaHei UI", 9),
        )

    def _partition_at(self, x, y):
        for index, (x0, y0, x1, y1) in self.partition_items.items():
            if x0 <= x <= x1 and y0 <= y <= y1:
                return index
        return None

    def _handle_band_motion(self, event):
        self.band_canvas.configure(
            cursor="hand2" if self._partition_at(event.x, event.y) is not None else ""
        )

    def _handle_band_click(self, event):
        index = self._partition_at(event.x, event.y)
        if index is None:
            return
        self.selected_partition = index
        self.selected_monitor_frequency = None
        self._load_selected_partition()
        if self.auto_open_frequency_var.get():
            frequency = self._first_enabled_frequency_in_partition(index)
            if frequency is not None:
                self._open_monitor_frequency(frequency)
                return
        self._render_monitor_detail()
        self.monitor_panel.grid_remove()
        self._redraw_band()

    def _first_enabled_frequency_in_partition(self, index):
        points = self.configs.get(index, {}).get("points", [])
        enabled = [point for point in points if point.get("enabled")]
        if not enabled:
            return None
        return sorted(enabled, key=lambda point: point["value"])[0]["value"]

    def _reload_config_from_file(self):
        if not self._load_config_file():
            messagebox.showwarning("配置加载失败", self.config_load_message, parent=self)
            self.status_label.configure(text=self.config_load_message)
            return

        self.selected_partition = 0
        self.selected_monitor_frequency = None
        self.monitor_states.clear()
        self._load_selected_partition()
        self._redraw_band()
        self._render_monitor_detail()
        self.monitor_panel.grid_remove()
        self.status_label.configure(text=self.config_load_message)
        messagebox.showinfo("配置已加载", self.config_load_message, parent=self)

    def _open_monitor_frequency(self, frequency):
        key = self._frequency_key(frequency)
        self.selected_monitor_frequency = key
        self.last_monitor_signature = ""
        self._get_monitor_state(key)
        if self.enable_realtime_stream_var.get() and not self.event_stream_running:
            self._start_event_stream()
        index = self._partition_index_for_frequency(float(key))
        if index is not None:
            self.selected_partition = index
            self.configs[index]["status"] = "monitoring"
        self.monitor_panel.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 18))
        self._render_point_list()
        self._render_monitor_detail()
        self._redraw_band()
        self.status_label.configure(text=f"正在监测 {float(key):.3f} MHz")
        if isinstance(self.latest_realtime_status, dict):
            self._apply_realtime_status(self.latest_realtime_status)
        self._request_realtime_status_once()

    def _build_live_monitor_placeholder(self):
        if self.selected_monitor_frequency is None:
            return None
        try:
            selected_mhz = float(self.selected_monitor_frequency)
        except (TypeError, ValueError):
            return None

        window_count = self._window_count()
        sources = (
            ("当前处理", self.active_processing),
            ("当前采集", self.active_capture),
        )
        for label, source in sources:
            if not isinstance(source, dict) or not source.get("running"):
                continue
            lower = float(source.get("lower_hz", 0) or 0) / 1_000_000.0
            upper = float(source.get("upper_hz", 0) or 0) / 1_000_000.0
            if lower > selected_mhz or selected_mhz > upper:
                continue
            iq_file = str(source.get("iq_file", "") or "")
            current_window = self._window_index_from_result({"iq_file": iq_file})
            if current_window is None:
                current_window = 0
            return {
                "frequency_hz": int(round(selected_mhz * 1_000_000.0)),
                "frequency_mhz": round(selected_mhz, 6),
                "decision": "",
                "triggered": False,
                "consecutive_bad_iq": 0,
                "required_consecutive_bad_iq": self._bad_threshold(),
                "window_files": window_count,
                "windows": [{"iq_file": iq_file, "segment_index": current_window + 1}],
                "latest_yamnet": {},
                "live_pending": True,
                "live_label": label,
                "range_label": f"{lower:.0f}-{upper:.0f} MHz",
                "current_window_index": current_window,
                "iq_file": iq_file,
            }
        return None

    def _monitor_tick(self):
        now = time.monotonic()
        if (
            self.enable_realtime_stream_var.get()
            and self.selected_monitor_frequency is not None
            and now - self.last_status_received_at > 8.0
            and now - self.last_status_poll_at > 8.0
            and not self.status_request_inflight
        ):
            self.last_status_poll_at = now
            self._request_realtime_status_once()
        if self.selected_monitor_frequency is not None and not self.event_stream_running:
            self._render_monitor_detail()
            self._redraw_band()
        self.after(1000, self._monitor_tick)

    def _write_realtime_log(self, line):
        now = time.monotonic()
        if line == self.last_realtime_log_line and now - self.last_realtime_log_at < 5.0:
            return
        self.last_realtime_log_line = line
        self.last_realtime_log_at = now
        try:
            self.realtime_log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.realtime_log_path.open("a", encoding="utf-8") as log_file:
                log_file.write(f"{time.strftime('%H:%M:%S')} {line}\n")
        except OSError:
            pass

    def _advance_monitor_window(self, frequency_key):
        state = self._get_monitor_state(frequency_key)
        if state["complete"]:
            state["windows"] = ["pending"] * self._window_count()
            state["current"] = 0
            state["bad_run"] = 0
            state["alarm"] = False
            state["complete"] = False

        current = state["current"]
        result = self._simulate_window_result(float(frequency_key), state["cycle"], current)
        state["windows"][current] = result

        if result == "bad":
            state["bad_run"] += 1
        else:
            state["bad_run"] = 0

        threshold = self._bad_threshold()
        state["alarm"] = state["bad_run"] >= threshold
        state["events"].insert(0, f"W{current + 1} {'异常' if result == 'bad' else '正常'}")
        state["events"] = state["events"][:4]

        next_window = current + 1
        if next_window >= self._window_count():
            state["cycle"] += 1
            state["complete"] = True
            next_window = self._window_count() - 1
        state["current"] = next_window

    def _simulate_window_result(self, frequency, cycle, window_index):
        seed = int(round(frequency * 1000))
        if (seed + cycle) % 4 == 0 and window_index in (1, 2, 3):
            return "bad"
        return "bad" if (seed + cycle * 11 + window_index * 17) % 10 < 3 else "good"

    def _sync_partition_status_from_monitor(self, frequency_key):
        index = self._partition_index_for_frequency(float(frequency_key))
        if index is None:
            return
        state = self._get_monitor_state(frequency_key)
        self._set_partition_status(index, "alarm" if state["alarm"] else "monitoring")

    def _set_partition_status(self, index, status):
        if index is None or index not in self.configs:
            return
        current = self.configs[index].get("status", "unconfigured")
        current_priority = self.STATUS_PRIORITY.get(current, 0)
        next_priority = self.STATUS_PRIORITY.get(status, 0)
        if next_priority >= current_priority:
            self.configs[index]["status"] = status

    def _apply_existing_alarm_statuses(self):
        for frequency_key, state in self.monitor_states.items():
            if not state.get("alarm"):
                continue
            try:
                frequency = float(frequency_key)
            except (TypeError, ValueError):
                continue
            self._set_partition_status(self._partition_index_for_frequency(frequency), "alarm")

    def _get_monitor_state(self, frequency_key):
        if frequency_key not in self.monitor_states:
            self.monitor_states[frequency_key] = {
                "windows": ["pending"] * self._window_count(),
                "current": 0,
                "cycle": 0,
                "bad_run": 0,
                "alarm": False,
                "complete": False,
                "events": [],
                "active": False,
                "active_session": "",
                "round_id": "",
                "last_raw_count": 0,
            }
        return self.monitor_states[frequency_key]

    @staticmethod
    def _normalize_backend_window_state(value):
        text = str(value or "").strip().upper()
        if text in {"ALARM", "BAD", "RED"}:
            return "bad"
        if text in {"NORMAL", "GOOD", "GREEN"}:
            return "good"
        if text in {"PENDING", "CURRENT", "CHECKING", "ACTIVE"}:
            return "current"
        return "pending"

    def _reset_monitor_round_state(self, state, round_id, current_window=0):
        window_count = self._window_count()
        state["round_id"] = str(round_id or "")
        state["windows"] = ["pending"] * window_count
        state["current"] = max(0, min(int(current_window or 0), window_count - 1))
        state["bad_run"] = 0
        state["alarm"] = False
        state["complete"] = False
        state["events"] = ["等待当前轮次检测结果"]
        state["decision"] = ""
        state["last_raw_count"] = 0

    def _frequency_key(self, frequency):
        return f"{float(frequency):.3f}"

    @staticmethod
    def _capture_session_key(path_text):
        text = str(path_text or "")
        marker = "_seg"
        if marker in text:
            return text.split(marker, 1)[0]
        return text

    def _window_index_from_result(self, window):
        try:
            segment_index = int(float(window.get("segment_index") or 0))
        except (TypeError, ValueError):
            segment_index = 0
        if segment_index <= 0:
            text = str(window.get("iq_file", "") or "")
            marker = "_seg"
            if marker in text:
                digits = []
                for char in text.split(marker, 1)[1]:
                    if char.isdigit():
                        digits.append(char)
                    else:
                        break
                if digits:
                    segment_index = int("".join(digits))
        if segment_index <= 0:
            return None
        return (segment_index - 1) % self._window_count()

    def _window_count(self):
        return max(1, int(self.SAMPLE_SECONDS / self.WINDOW_SECONDS))

    def _bad_threshold(self):
        return max(1, math.ceil(self._window_count() * self.BAD_RATIO))

    @staticmethod
    def _max_consecutive_bad(window_states):
        best = 0
        current = 0
        for value in window_states:
            if value == "bad":
                current += 1
                best = max(best, current)
            else:
                current = 0
        return best

    def _render_monitor_detail(self):
        sample_text = f"采集时长：{self.SAMPLE_SECONDS} s"
        split_text = f"窗口划分：{self._window_count()} x {self.WINDOW_SECONDS} s"
        rule_text = f"报警规则：当前轮次Bad达到 {self._bad_threshold()} / {self._window_count()}"

        self.sample_label.configure(text=sample_text)
        self.window_split_label.configure(text=split_text)
        self.alarm_rule_label.configure(text=rule_text)

        if self.selected_monitor_frequency is None:
            self.monitor_title.configure(text="频点监测详情 - 未打开频点")
            self.current_window_label.configure(text="当前窗口：-")
            self.bad_count_label.configure(text="Bad窗口：-")
            self.bad_run_label.configure(text="当前轮次Bad：-")
            self.alarm_state_label.configure(text="未监测", fg="#64748b")
            for card in self.monitor_window_cards:
                self._style_window_card(card, "pending")
            for label in self.event_labels:
                label.configure(text="-", fg="#475569")
            return

        state = self._get_monitor_state(self.selected_monitor_frequency)
        frequency = float(self.selected_monitor_frequency)
        title_suffix = "" if state.get("active") else "（历史结果，当前未采集该频段）"
        self.monitor_title.configure(text=f"频点监测详情 - {frequency:.3f} MHz{title_suffix}")
        self.current_window_label.configure(
            text=(
                f"当前窗口：{state['current'] + 1} / {self._window_count()}"
                if state.get("active")
                else "当前窗口：等待轮询到该频段"
            )
        )

        bad_count = state["windows"].count("bad")
        self.bad_count_label.configure(text=f"Bad窗口：{bad_count} / {self._window_count()}")
        self.bad_run_label.configure(text=f"当前轮次Bad：{state['bad_run']}")
        if not state.get("active"):
            self.alarm_state_label.configure(text="等待轮询", fg="#64748b")
        elif state["alarm"]:
            self.alarm_state_label.configure(text="报警", fg="#dc2626")
        elif state["bad_run"] > 0:
            self.alarm_state_label.configure(text="预警中", fg="#f97316")
        else:
            self.alarm_state_label.configure(text="正常", fg="#16a34a")

        for index, card in enumerate(self.monitor_window_cards):
            status = state["windows"][index]
            if (
                index == state["current"]
                and status == "pending"
                and not state["complete"]
            ):
                status = "current"
            self._style_window_card(card, status)

        events = list(state["events"])
        if not state.get("active"):
            processing_lower = float(self.active_processing.get("lower_hz", 0) or 0) / 1_000_000.0
            processing_upper = float(self.active_processing.get("upper_hz", 0) or 0) / 1_000_000.0
            active_lower = float(self.active_capture.get("lower_hz", 0) or 0) / 1_000_000.0
            active_upper = float(self.active_capture.get("upper_hz", 0) or 0) / 1_000_000.0
            if self.active_processing.get("running") and processing_upper > processing_lower:
                events.insert(0, f"当前处理 {processing_lower:.0f}-{processing_upper:.0f} MHz，等待轮询到本频点")
            elif self.active_capture.get("running") and active_upper > active_lower:
                events.insert(0, f"当前采集 {active_lower:.0f}-{active_upper:.0f} MHz，等待轮询到本频点")
            else:
                events.insert(0, "监测未启动或正在预热")
        for index, label in enumerate(self.event_labels):
            if index >= len(events):
                label.configure(text="-", fg="#475569")
                continue
            text = events[index]
            color = "#dc2626" if ("异常" in text or "Bad" in text or "ALARM" in text) else "#16a34a"
            label.configure(text=text, fg=color)

    def _style_window_card(self, card, status):
        meta = {
            "good": ("#dcfce7", "#16a34a", "Good"),
            "bad": ("#fee2e2", "#dc2626", "Bad"),
            "current": ("#ffedd5", "#f97316", "检测中"),
            "pending": ("#f1f5f9", "#64748b", "未开始"),
        }[status]
        bg, fg, text = meta
        card["frame"].configure(bg=bg, highlightbackground=fg)
        card["title"].configure(bg=bg, fg="#111827")
        card["result"].configure(bg=bg, fg=fg, text=text)

    def _load_selected_partition(self):
        self.draft_points = copy.deepcopy(self.configs[self.selected_partition]["points"])
        self._build_config_panel()
        self._render_point_list()
        start, end = self.partitions[self.selected_partition]
        self.status_label.configure(text=f"正在配置 {start}-{end} MHz 分区")

    def _render_point_list(self):
        for child in self.point_list.winfo_children():
            child.destroy()

        self.point_vars.clear()
        if not self.draft_points:
            empty = tk.Label(
                self.point_list,
                text="尚未添加监测频点",
                bg="#ffffff",
                fg="#64748b",
                font=("Microsoft YaHei UI", 10),
            )
            empty.grid(row=0, column=0, sticky="ew", padx=14, pady=18)
        else:
            for row, point in enumerate(self.draft_points):
                var = tk.BooleanVar(value=point["enabled"])
                var.trace_add("write", self._make_enabled_trace(row, var))
                self.point_vars.append(var)

                item = tk.Frame(self.point_list, bg="#ffffff")
                item.grid(row=row * 2, column=0, sticky="ew")
                item.columnconfigure(1, weight=1, minsize=128)
                row_bg = "#eff6ff" if self._frequency_key(point["value"]) == self.selected_monitor_frequency else "#ffffff"
                item.configure(bg=row_bg)

                check = ttk.Checkbutton(item, variable=var)
                check.grid(row=0, column=0, sticky="w", padx=(8, 6), pady=10)

                tk.Label(
                    item,
                    text=f"{point['value']:.3f} MHz",
                    bg=row_bg,
                    fg="#111827",
                    font=("Microsoft YaHei UI", 11),
                    anchor="w",
                ).grid(row=0, column=1, sticky="ew", padx=(0, 8))

                ttk.Button(
                    item,
                    text="打开",
                    width=5,
                    command=lambda value=point["value"]: self._open_monitor_frequency(value),
                ).grid(row=0, column=2, sticky="e", padx=(0, 6))

                ttk.Button(
                    item,
                    text="删除",
                    width=5,
                    command=lambda current=row: self._delete_frequency(current),
                ).grid(row=0, column=3, sticky="e", padx=(0, 8))

                if row < len(self.draft_points) - 1:
                    ttk.Separator(self.point_list, orient="horizontal").grid(
                        row=row * 2 + 1,
                        column=0,
                        sticky="ew",
                    )

        self._update_count_label()

    def _make_enabled_trace(self, index, var):
        def update_enabled(*_args):
            if index < len(self.draft_points):
                self.draft_points[index]["enabled"] = var.get()
                self._update_count_label()

        return update_enabled

    def _update_count_label(self):
        enabled_count = sum(1 for point in self.draft_points if point["enabled"])
        self.count_label.configure(text=f"当前已选择 {enabled_count} 个监测频点")

    def _add_frequency(self):
        start, end = self.partitions[self.selected_partition]
        try:
            value = round(float(self.frequency_var.get()), 3)
        except ValueError:
            messagebox.showwarning("频点格式错误", "请输入有效的 MHz 数值。", parent=self)
            return

        if not start <= value < end:
            messagebox.showwarning(
                "频点超出范围",
                f"当前分区只允许添加 {start:.3f} MHz 到 {end:.3f} MHz 之间的频点。",
                parent=self,
            )
            return

        if any(abs(point["value"] - value) < 0.0005 for point in self.draft_points):
            messagebox.showinfo("频点已存在", f"{value:.3f} MHz 已在列表中。", parent=self)
            return

        self.draft_points.append({"value": value, "enabled": True})
        self.draft_points.sort(key=lambda point: point["value"])
        self._render_point_list()

    def _delete_frequency(self, index):
        if index < len(self.draft_points):
            del self.draft_points[index]
            self._render_point_list()

    def _clear_points(self):
        if not self.draft_points:
            return
        if not messagebox.askyesno("清空频点", "确认清空当前分区的所有监测频点？", parent=self):
            return
        self.draft_points = []
        self._render_point_list()

    def _enabled_frequencies(self):
        values = []
        for config in self.configs.values():
            for point in config["points"]:
                if point["enabled"]:
                    values.append(round(float(point["value"]), 3))
        return sorted(set(values))

    def _serialize_config(self):
        partitions = []
        for index, (start, end) in enumerate(self.partitions):
            points = self.configs[index]["points"]
            if not points:
                continue
            partitions.append(
                {
                    "range": f"{start}-{end}",
                    "status": self.configs[index]["status"],
                    "points": [
                        {
                            "frequency": round(float(point["value"]), 3),
                            "enabled": bool(point["enabled"]),
                        }
                        for point in points
                    ],
                }
            )
        return {"partitions": partitions}

    def _write_config_files(self):
        data = self._serialize_config()
        self.config_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        enabled_freqs = self._enabled_frequencies()
        self.txt_config_path.write_text(
            "\n".join(f"{freq:.3f}" for freq in enabled_freqs) + ("\n" if enabled_freqs else ""),
            encoding="utf-8",
        )

        if self.realtime_target_path.exists():
            try:
                target = json.loads(self.realtime_target_path.read_text(encoding="utf-8-sig"))
                if not isinstance(target, dict):
                    target = {}
            except (OSError, json.JSONDecodeError):
                target = {}
            target.setdefault("group_start", "118M")
            target.setdefault("group_width", "2M")
            target.setdefault("sample_rate", "2.048M")
            target.setdefault("duration", 5)
            target.setdefault("interval", 1)
            target.setdefault("gain", "30")
            target.setdefault("tuner_bandwidth", "0")
            target["target_freqs"] = [f"{freq:.3f}M" for freq in enabled_freqs]
            self.realtime_target_path.write_text(
                json.dumps(target, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        return enabled_freqs

    def _build_target_payload(self, enabled_freqs):
        target = {}
        if self.realtime_target_path.exists():
            try:
                target = json.loads(self.realtime_target_path.read_text(encoding="utf-8-sig"))
                if not isinstance(target, dict):
                    target = {}
            except (OSError, json.JSONDecodeError):
                target = {}
        target.setdefault("group_start", "118M")
        target.setdefault("group_width", "2M")
        target.setdefault("sample_rate", "2.048M")
        target.setdefault("duration", 5)
        target.setdefault("interval", 1)
        target.setdefault("gain", "30")
        target.setdefault("tuner_bandwidth", "0")
        target["target_freqs"] = [f"{freq:.3f}M" for freq in enabled_freqs]
        return target

    def _sync_to_orangepi(self, enabled_freqs):
        base_url = self.control_url
        token = self.control_token
        target = self._build_target_payload(enabled_freqs)
        payload = json.dumps({"target_config": target}, ensure_ascii=False).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json; charset=utf-8",
        }
        if token:
            headers["X-Control-Token"] = token
        req = request.Request(base_url + "/api/config", data=payload, headers=headers, method="POST")
        with request.urlopen(req, timeout=10) as response:
            result = json.loads(response.read().decode("utf-8"))
        if not result.get("ok"):
            raise RuntimeError(result.get("error", "unknown error"))
        return base_url

    def _request_json(self, path, timeout=8):
        headers = {"Accept": "application/json"}
        if self.control_token:
            headers["X-Control-Token"] = self.control_token
        req = request.Request(self.control_url + path, headers=headers, method="GET")
        with request.urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def _remote_is_busy(self):
        try:
            payload = self._request_json("/api/status?logs=0&lite=1")
        except Exception as error:
            return True, f"无法确认香橙派运行状态：{error}"
        status = payload.get("status", {}) if isinstance(payload, dict) else {}
        processes = status.get("processes", {}) if isinstance(status, dict) else {}
        operation = status.get("operation", {}) if isinstance(status, dict) else {}
        self.remote_processes = processes
        if operation.get("running"):
            return True, "香橙派正在执行启动/停止等后台任务，暂时不能修改频点。"
        if processes.get("capture", {}).get("running"):
            return True, (
                "当前采集还在运行，不能直接修改频点。\n\n"
                "请先在监测控制界面点“暂停采集，让处理追完”，再保存频点配置。"
            )
        return False, ""
    def _start_event_stream(self):
        if not self.enable_realtime_stream_var.get():
            return
        if self.event_stream_running:
            return
        self.event_stream_running = True
        generation = self.event_stream_generation

        def worker():
            while generation == self.event_stream_generation:
                try:
                    headers = {"Accept": "text/event-stream"}
                    if self.control_token:
                        headers["X-Control-Token"] = self.control_token
                    req = request.Request(
                        self.control_url + "/api/events?logs=0&monitor=1&lite=1&interval=0.75",
                        headers=headers,
                        method="GET",
                    )
                    with request.urlopen(req, timeout=15) as response:
                        event_lines = []
                        for raw_line in response:
                            if generation != self.event_stream_generation:
                                return
                            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                            if line:
                                event_lines.append(line)
                                continue
                            data_lines = [
                                item[6:]
                                for item in event_lines
                                if item.startswith("data: ")
                            ]
                            event_lines = []
                            if data_lines:
                                payload = json.loads("\n".join(data_lines))
                                status = payload.get("status", {})
                                if isinstance(status, dict):
                                    self.push_queue.put(("STATUS", status))
                except Exception as error:
                    self.push_queue.put(("ERROR", str(error)))
                    return

        threading.Thread(target=worker, daemon=True).start()

    def _request_realtime_status_once(self):
        if self.status_request_inflight:
            return
        self.status_request_inflight = True

        def worker():
            try:
                payload = self._request_json("/api/status?logs=0&monitor=1&lite=1", timeout=5)
                status = payload.get("status", {}) if isinstance(payload, dict) else {}
                if isinstance(status, dict):
                    self.push_queue.put(("STATUS", status))
            except Exception as error:
                self.push_queue.put(("ERROR", str(error)))
            finally:
                self.status_request_inflight = False

        threading.Thread(target=worker, daemon=True).start()

    def _toggle_realtime_stream(self):
        if self.enable_realtime_stream_var.get():
            self.status_label.configure(text="正在连接香橙派实时窗口推送...")
            self._start_event_stream()
        else:
            self._stop_event_stream("实时窗口推送已关闭，频点配置保持轻量模式。")

    def _stop_event_stream(self, message):
        self.event_stream_generation += 1
        self.event_stream_running = False
        self.status_label.configure(text=message)

    def _drain_push_queue(self):
        while True:
            try:
                kind, payload = self.push_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "STATUS":
                self._apply_realtime_status(payload)
            elif kind == "ERROR":
                self.status_label.configure(text=f"实时推送断开，正在等待重连：{payload}")
                self.event_stream_running = False
                if self.enable_realtime_stream_var.get():
                    self.after(2000, self._start_event_stream)
        self.after(200, self._drain_push_queue)

    def _apply_realtime_status(self, status):
        self.last_status_received_at = time.monotonic()
        self.latest_realtime_status = status
        processes = status.get("processes", {})
        if isinstance(processes, dict):
            self.remote_processes = processes
        active_capture = status.get("active_capture", {})
        self.active_capture = active_capture if isinstance(active_capture, dict) else {"running": False}
        active_processing = status.get("active_processing", {})
        self.active_processing = active_processing if isinstance(active_processing, dict) else {"running": False}
        monitor = status.get("monitor", {})
        frequencies = monitor.get("frequencies", {}) if isinstance(monitor, dict) else {}
        if not isinstance(frequencies, dict):
            self._write_realtime_log("收到状态，但 monitor.frequencies 不是字典")
            return
        summary_parts = []
        for item in frequencies.values():
            if not isinstance(item, dict):
                continue
            mhz = item.get("frequency_mhz", "?")
            windows = item.get("windows", [])
            if not isinstance(windows, list):
                windows = []
            latest = windows[-1] if windows else {}
            segment = latest.get("segment_index", "-") if isinstance(latest, dict) else "-"
            bad = latest.get("segment_bad", "") if isinstance(latest, dict) else ""
            decision = item.get("decision", "")
            summary_parts.append(f"{mhz}MHz W{segment} {'Bad' if bad else 'Normal'} {decision}".strip())
        self._write_realtime_log(
            f"状态={status.get('machine_state', '')} 频点窗口={'; '.join(summary_parts) if summary_parts else '空'}"
        )
        self._update_alarm_info_from_status(status, frequencies)
        if frequencies:
            self.status_label.configure(
                text=f"实时窗口已更新 {time.strftime('%H:%M:%S')}：{len(frequencies)} 个频点"
            )
        signature = json.dumps(frequencies, sort_keys=True, ensure_ascii=False)
        active_signature = json.dumps(self.active_capture, sort_keys=True, ensure_ascii=False)
        processing_signature = json.dumps(self.active_processing, sort_keys=True, ensure_ascii=False)
        selected_signature = str(self.selected_monitor_frequency or "")
        combined_signature = signature + active_signature + processing_signature + selected_signature
        if combined_signature == self.last_monitor_signature:
            return
        self.last_monitor_signature = combined_signature

        for index, config in self.configs.items():
            config["status"] = "configured" if any(point["enabled"] for point in config["points"]) else "unconfigured"
        for state in self.monitor_states.values():
            state["active"] = False

        active_lower = float(self.active_capture.get("lower_hz", 0) or 0) / 1_000_000.0
        active_upper = float(self.active_capture.get("upper_hz", 0) or 0) / 1_000_000.0
        active_running = bool(self.active_capture.get("running")) and active_upper > active_lower
        processing_lower = float(self.active_processing.get("lower_hz", 0) or 0) / 1_000_000.0
        processing_upper = float(self.active_processing.get("upper_hz", 0) or 0) / 1_000_000.0
        processing_running = bool(self.active_processing.get("running")) and processing_upper > processing_lower
        processing_session = self._capture_session_key(self.active_processing.get("iq_file", ""))

        if not frequencies:
            placeholder = self._build_live_monitor_placeholder()
            if placeholder is not None:
                frequencies = {str(placeholder["frequency_hz"]): placeholder}

        if active_running:
            for index, config in self.configs.items():
                for point in config["points"]:
                    if not point["enabled"]:
                        continue
                    mhz = float(point["value"])
                    if active_lower <= mhz <= active_upper:
                        self._set_partition_status(index, "monitoring")
                        key = self._frequency_key(mhz)
                        state = self._get_monitor_state(key)
                        expected_session = processing_session if processing_running and processing_lower <= mhz <= processing_upper else self._capture_session_key(self.active_capture.get("iq_file", ""))
                        if expected_session and state.get("active_session") != expected_session:
                            state["windows"] = ["pending"] * self._window_count()
                            state["current"] = 0
                            state["bad_run"] = 0
                            state["alarm"] = False
                            state["complete"] = False
                            state["events"] = ["等待当前频段检测结果"]
                            state["decision"] = ""
                            state["last_raw_count"] = 0
                            state["active_session"] = expected_session
                        state["active"] = True

        self._apply_existing_alarm_statuses()

        for item in frequencies.values():
            try:
                mhz = float(item.get("frequency_mhz", 0.0))
            except (TypeError, ValueError):
                continue
            if mhz <= 0:
                continue
            key = self._frequency_key(mhz)
            state = self._get_monitor_state(key)
            round_id = str(item.get("round_id", "") or "")
            backend_states = item.get("window_states", [])
            if round_id and state.get("round_id") != round_id:
                self._reset_monitor_round_state(state, round_id, int(item.get("current_window_index", 0) or 0))

            if item.get("live_pending"):
                current_window = int(item.get("current_window_index", 0) or 0)
                current_window = max(0, min(current_window, self._window_count() - 1))
                state["round_id"] = round_id or state.get("round_id", "")
                state["windows"] = ["pending"] * self._window_count()
                state["current"] = current_window
                state["bad_run"] = 0
                state["alarm"] = False
                state["complete"] = False
                state["events"] = [
                    f"{item.get('current_band', '当前处理')}，当前窗口 {current_window + 1} / {self._window_count()}",
                ]
                state["decision"] = item.get("decision", "")
                state["active"] = True
                partition = self._partition_index_for_frequency(mhz)
                if partition is not None:
                    self._set_partition_status(partition, "monitoring")
                continue

            is_processing_frequency = bool(processing_running and processing_lower <= mhz <= processing_upper)
            is_active_frequency = is_processing_frequency or bool(active_running and active_lower <= mhz <= active_upper)
            all_windows = item.get("windows", [])

            if isinstance(backend_states, list) and backend_states:
                window_states = [self._normalize_backend_window_state(value) for value in backend_states]
                window_count = self._window_count()
                if len(window_states) != window_count:
                    window_states = (window_states + ["pending"] * window_count)[:window_count]

                current_window = int(item.get("current_window_index", 0) or 0)
                current_window = max(0, min(current_window, window_count - 1))
                if not any(value == "current" for value in window_states) and not any(value == "pending" for value in window_states):
                    current_window = min(current_window, window_count - 1)
                    if current_window >= 0 and current_window < window_count and window_states[current_window] == "pending":
                        window_states[current_window] = "current"

                events = []
                for window in all_windows[-window_count:]:
                    window_index = int(window.get("segment_index", 0) or 0)
                    if window_index <= 0 or window_index > window_count:
                        continue
                    is_bad = bool(window.get("segment_bad"))
                    prob = float(window.get("max_prob", 0.0) or 0.0)
                    label = "Bad" if is_bad else "Normal"
                    events.insert(0, f"W{window_index} {label} p={prob:.2f}")

                state["windows"] = window_states
                state["current"] = current_window
                bad_count = int(item.get("bad_count", window_states.count("bad")) or 0)
                state["bad_run"] = bad_count
                state["alarm"] = bool(item.get("is_round_alarm")) or bad_count >= self._bad_threshold()
                state["complete"] = not any(value == "pending" for value in window_states) and not any(value == "current" for value in window_states)
                state["events"] = events[:4] or [f"{item.get('current_band', '当前轮次')}，当前窗口 {current_window + 1} / {window_count}"]
                state["decision"] = item.get("decision", "")
                state["active"] = bool(item.get("active", is_active_frequency))

                partition = self._partition_index_for_frequency(mhz)
                if partition is not None and state["active"]:
                    if state["alarm"]:
                        self._set_partition_status(partition, "alarm")
                    elif any(value == "bad" for value in state["windows"]):
                        self._set_partition_status(partition, "signal")
                    elif any(value in {"good", "bad", "current"} for value in state["windows"]):
                        self._set_partition_status(partition, "monitoring")
                continue

            if is_processing_frequency and processing_session:
                raw_windows = [
                    window
                    for window in all_windows
                    if self._capture_session_key(window.get("iq_file", "")) == processing_session
                ]
            else:
                raw_windows = all_windows
            window_states = ["pending"] * self._window_count()
            events = []
            fallback_index = 0
            for window in raw_windows[-self._window_count():]:
                is_bad = bool(window.get("segment_bad"))
                window_index = self._window_index_from_result(window)
                if window_index is None:
                    window_index = min(fallback_index, self._window_count() - 1)
                    fallback_index += 1
                window_states[window_index] = "bad" if is_bad else "good"
                prob = float(window.get("max_prob", 0.0) or 0.0)
                label = "Bad" if is_bad else "Normal"
                events.insert(0, f"W{window_index + 1} {label} p={prob:.2f}")

            state["windows"] = window_states
            filled_indexes = [
                index
                for index, value in enumerate(window_states)
                if value != "pending"
            ]
            state["current"] = min((max(filled_indexes) + 1) if filled_indexes else 0, self._window_count() - 1)
            state["bad_run"] = self._max_consecutive_bad(window_states)
            state["alarm"] = state["bad_run"] >= self._bad_threshold()
            state["complete"] = len(raw_windows) >= self._window_count()
            state["events"] = events[:4]
            state["decision"] = item.get("decision", "")
            state["active"] = is_active_frequency

            partition = self._partition_index_for_frequency(mhz)
            if partition is not None and state["active"]:
                if state["alarm"]:
                    self._set_partition_status(partition, "alarm")
                elif any(value == "bad" for value in state["windows"]):
                    self._set_partition_status(partition, "signal")
                elif raw_windows:
                    self._set_partition_status(partition, "monitoring")

        if self.selected_monitor_frequency is not None:
            self._render_monitor_detail()
        band_signature = json.dumps(
            {
                "statuses": {index: config["status"] for index, config in self.configs.items()},
                "selected_partition": self.selected_partition,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        if band_signature != self.last_band_signature:
            self.last_band_signature = band_signature
            self._redraw_band()

    def _save_selected_partition(self):
        busy, reason = self._remote_is_busy()
        if busy:
            messagebox.showwarning("运行中不能修改频点", reason, parent=self)
            self.status_label.configure(text="监测运行中，频点配置未保存。请先停止监测。")
            return

        enabled_count = sum(1 for point in self.draft_points if point["enabled"])
        status = "configured" if enabled_count else "unconfigured"
        self.configs[self.selected_partition] = {
            "status": status,
            "points": copy.deepcopy(self.draft_points),
        }
        start, end = self.partitions[self.selected_partition]
        try:
            enabled_freqs = self._write_config_files()
        except OSError as error:
            messagebox.showerror("保存失败", f"本地配置文件写入失败：{error}", parent=self)
            return
        try:
            remote_url = self._sync_to_orangepi(enabled_freqs)
        except Exception as error:
            messagebox.showwarning(
                "香橙派同步失败",
                f"本地配置已保存，但同步到香橙派失败：\n{error}\n\n请检查香橙派连接后再保存一次。",
                parent=self,
            )
            return
        total_count = len(enabled_freqs)
        self.status_label.configure(
            text=(
                f"已保存 {start}-{end} MHz：{enabled_count} 个监测频点；"
                f"总启用 {total_count} 个，已同步到香橙派 {remote_url}"
            )
        )
        self._redraw_band()


if __name__ == "__main__":
    app = VhfFrequencyApp()
    app.mainloop()

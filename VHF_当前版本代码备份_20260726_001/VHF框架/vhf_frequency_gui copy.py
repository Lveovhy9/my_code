import copy
import json
import math
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk


class VhfFrequencyApp(tk.Tk):
    START_MHZ = 118
    END_MHZ = 136
    STEP_MHZ = 2
    SAMPLE_SECONDS = 5
    WINDOW_SECONDS = 1
    BAD_RATIO = 0.6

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

        self._configure_style()
        self._build_layout()
        self._load_selected_partition()
        self._redraw_band()
        self._render_monitor_detail()
        self.after(self.WINDOW_SECONDS * 1000, self._monitor_tick)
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

        ttk.Button(
            header,
            text="重新加载配置",
            style="Ghost.TButton",
            command=self._reload_config_from_file,
        ).grid(row=0, column=2, sticky="e")

        description = ttk.Label(
            header,
            text="点击下方 2 MHz 分区，为该范围选择一个或多个监测频点；也可从本地配置文件自动加载",
            style="Body.TLabel",
            font=("Microsoft YaHei UI", 12),
        )
        description.grid(row=1, column=0, columnspan=3, sticky="w", pady=(14, 18))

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
            text="连续Bad：-",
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
        actions.columnconfigure(1, weight=1)

        ttk.Button(
            actions,
            text="清空",
            style="Danger.TButton",
            command=self._clear_points,
        ).grid(row=0, column=0, sticky="w")

        ttk.Button(
            actions,
            text="保存",
            style="Primary.TButton",
            command=self._save_selected_partition,
        ).grid(row=0, column=2, sticky="e", padx=(0, 12))

        ttk.Button(
            actions,
            text="取消",
            style="Ghost.TButton",
            command=self._load_selected_partition,
        ).grid(row=0, column=3, sticky="e")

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
        self._load_selected_partition()
        self._redraw_band()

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
        self.status_label.configure(text=self.config_load_message)
        messagebox.showinfo("配置已加载", self.config_load_message, parent=self)

    def _open_monitor_frequency(self, frequency):
        key = self._frequency_key(frequency)
        self.selected_monitor_frequency = key
        self._get_monitor_state(key)
        index = self._partition_index_for_frequency(float(key))
        if index is not None:
            self.selected_partition = index
            self.configs[index]["status"] = "monitoring"
        self._render_point_list()
        self._render_monitor_detail()
        self._redraw_band()
        self.status_label.configure(text=f"正在监测 {float(key):.3f} MHz")

    def _monitor_tick(self):
        if self.selected_monitor_frequency is not None:
            self._advance_monitor_window(self.selected_monitor_frequency)
            self._sync_partition_status_from_monitor(self.selected_monitor_frequency)
            self._render_monitor_detail()
            self._redraw_band()
        self.after(self.WINDOW_SECONDS * 1000, self._monitor_tick)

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
        self.configs[index]["status"] = "alarm" if state["alarm"] else "monitoring"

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
            }
        return self.monitor_states[frequency_key]

    def _frequency_key(self, frequency):
        return f"{float(frequency):.3f}"

    def _window_count(self):
        return max(1, int(self.SAMPLE_SECONDS / self.WINDOW_SECONDS))

    def _bad_threshold(self):
        return max(1, math.ceil(self._window_count() * self.BAD_RATIO))

    def _render_monitor_detail(self):
        sample_text = f"采集时长：{self.SAMPLE_SECONDS} s"
        split_text = f"窗口划分：{self._window_count()} x {self.WINDOW_SECONDS} s"
        rule_text = f"报警规则：连续Bad达到 {self._bad_threshold()} / {self._window_count()}"

        self.sample_label.configure(text=sample_text)
        self.window_split_label.configure(text=split_text)
        self.alarm_rule_label.configure(text=rule_text)

        if self.selected_monitor_frequency is None:
            self.monitor_title.configure(text="频点监测详情 - 未打开频点")
            self.current_window_label.configure(text="当前窗口：-")
            self.bad_count_label.configure(text="Bad窗口：-")
            self.bad_run_label.configure(text="连续Bad：-")
            self.alarm_state_label.configure(text="未监测", fg="#64748b")
            for card in self.monitor_window_cards:
                self._style_window_card(card, "pending")
            for label in self.event_labels:
                label.configure(text="-", fg="#475569")
            return

        state = self._get_monitor_state(self.selected_monitor_frequency)
        frequency = float(self.selected_monitor_frequency)
        self.monitor_title.configure(text=f"频点监测详情 - {frequency:.3f} MHz")
        self.current_window_label.configure(
            text=f"当前窗口：{state['current'] + 1} / {self._window_count()}"
        )

        bad_count = state["windows"].count("bad")
        self.bad_count_label.configure(text=f"Bad窗口：{bad_count} / {self._window_count()}")
        self.bad_run_label.configure(text=f"连续Bad：{state['bad_run']}")
        if state["alarm"]:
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

        events = state["events"]
        for index, label in enumerate(self.event_labels):
            if index >= len(events):
                label.configure(text="-", fg="#475569")
                continue
            text = events[index]
            color = "#dc2626" if "异常" in text else "#16a34a"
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
                item.columnconfigure(1, weight=1)
                row_bg = "#eff6ff" if self._frequency_key(point["value"]) == self.selected_monitor_frequency else "#ffffff"
                item.configure(bg=row_bg)

                check = ttk.Checkbutton(item, variable=var)
                check.grid(row=0, column=0, sticky="w", padx=(10, 8), pady=10)

                tk.Label(
                    item,
                    text=f"{point['value']:.3f} MHz",
                    bg=row_bg,
                    fg="#111827",
                    font=("Microsoft YaHei UI", 12),
                ).grid(row=0, column=1, sticky="w")

                ttk.Button(
                    item,
                    text="打开",
                    command=lambda value=point["value"]: self._open_monitor_frequency(value),
                ).grid(row=0, column=2, sticky="e", padx=(0, 8))

                ttk.Button(
                    item,
                    text="删除",
                    command=lambda current=row: self._delete_frequency(current),
                ).grid(row=0, column=3, sticky="e", padx=(0, 10))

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

    def _save_selected_partition(self):
        enabled_count = sum(1 for point in self.draft_points if point["enabled"])
        status = "configured" if enabled_count else "unconfigured"
        self.configs[self.selected_partition] = {
            "status": status,
            "points": copy.deepcopy(self.draft_points),
        }
        start, end = self.partitions[self.selected_partition]
        self.status_label.configure(text=f"已保存 {start}-{end} MHz：{enabled_count} 个监测频点")
        self._redraw_band()


if __name__ == "__main__":
    app = VhfFrequencyApp()
    app.mainloop()

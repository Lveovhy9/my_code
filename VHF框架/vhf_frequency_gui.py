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

import hashlib
import shutil
import subprocess
import sys

REALTIME_PROJECT_DIR = Path(__file__).resolve().parent.parent / "VHF_统一总控台_实时读取改进"
if str(REALTIME_PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(REALTIME_PROJECT_DIR))

from orangepi_api_client import OrangePiApiClient
from orangepi_control_urls import control_url_choices, default_control_url, normalize_control_url

WINSCP_EXE = Path("D:/WinSCP/WinSCP.com")
ORANGEPI_USER = "orangepi"
ORANGEPI_PASSWORD = "orangepi"
ORANGEPI_PROJECT_DIR = "/home/orangepi/vhf_realtime_control_center_20260707"


class VhfFrequencyApp(tk.Tk):
    START_MHZ = 118
    END_MHZ = 136
    STEP_MHZ = 2
    SAMPLE_SECONDS = 5
    WINDOW_SECONDS = 1
    BAD_RATIO = 0.6
    CONFIG_MODE_CUSTOM = "自定义配置"
    CONFIG_MODE_FULL_AUTO = "全频段自动轮询（118-136 MHz）"
    REALTIME_PROJECT_DIR = REALTIME_PROJECT_DIR
    FULL_BAND_PRESET_PATH = Path(__file__).with_name("full_band_auto_118_136.json")
    CUSTOM_CONFIG_PATH = Path(__file__).with_name("monitor_points_custom.json")
    LOCAL_ALARM_ARTIFACT_DIR = REALTIME_PROJECT_DIR / "alarm_artifacts"
    ALARM_DETAIL_VIEWER = Path(__file__).resolve().parent.parent / "VHF-报警iq图" / "main.py"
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
    BAND_DISPLAY_META = {
        "idle": {
            "label": "未检测",
            "fill": "#f8fafc",
            "badge": "#8b949e",
            "bullet": "#64748b",
        },
        "normal": {
            "label": "正常",
            "fill": "#f0fdf4",
            "badge": "#34a853",
            "bullet": "#34a853",
        },
        "alarm": {
            "label": "报警",
            "fill": "#fef2f2",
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
        self.custom_config_path = self.CUSTOM_CONFIG_PATH
        self.realtime_target_path = (
            Path(__file__).resolve().parent.parent
            / "VHF_统一总控台_实时读取改进"
            / "rtl_iq_capture_windows"
            / "target_freqs_auto_group.json"
        )
        self.control_url = normalize_control_url(os.environ.get("VHF_CONTROL_URL", "")) or default_control_url()
        self.control_url_choices = control_url_choices()
        self.control_url_var = tk.StringVar(value=self.control_url)
        self.control_token = os.environ.get("VHF_CONTROL_TOKEN", "")
        self.control_token_var = tk.StringVar(value=self.control_token)
        self.config_load_message = ""
        self.configs = self._build_initial_configs()
        self._load_config_file()
        self.config_mode_var = tk.StringVar(
            value=(
                self.CONFIG_MODE_FULL_AUTO
                if self._is_full_band_auto_config()
                else self.CONFIG_MODE_CUSTOM
            )
        )
        self.band_display_states = {index: "idle" for index in self.configs}
        self.band_frequency_states = {}
        self.band_result_seen = set()
        self.band_results_initialized = False
        self.selected_partition = 0
        self.active_partition = None
        self.frequency_config_locked = False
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
        self.result_log_seen = set()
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
        self.live_result_text = None
        self.control_busy = False
        self.control_current_operation = ""
        self.control_operation_started = 0.0
        self.control_waiting_for_remote_start = False
        self.control_state_var = tk.StringVar(value="未连接")
        self.control_summary_var = tk.StringVar(value="先点击“连接/刷新”确认香橙派状态。")
        self.control_operation_var = tk.StringVar(value="空闲")
        self.control_buttons = []
        self.control_status_tree = None
        self.control_log_text = None
        self.auto_open_frequency_var = tk.BooleanVar(value=False)
        self.enable_realtime_stream_var = tk.BooleanVar(value=True)

        self._configure_style()
        self._build_layout()
        self._load_selected_partition()
        self._redraw_band()
        self._render_monitor_detail()
        self.after(200, self._drain_push_queue)
        self.after(1000, self._monitor_tick)
        self.after(1000, self._update_control_operation_clock)
        self.after(300, self._start_event_stream)
        if self.config_load_message:
            self.status_label.configure(text=self.config_load_message)
        self._render_control_status(self.latest_realtime_status or {})

    def _build_initial_configs(self):
        return {
            index: self._default_band_config(index)
            for index in range(len(self.partitions))
        }

    def _default_band_config(self, index):
        start, end = self.partitions[index]
        return {
            "status": "unconfigured",
            "points": [],
            "name": f"Band {index + 1}",
            "start_freq": float(start),
            "end_freq": float(end),
            "mode": "manual",
            "total_time": float(self.SAMPLE_SECONDS),
            "sample_time": float(self.WINDOW_SECONDS),
            "interval": 0.0,
        }

    @staticmethod
    def _coerce_float(value, default):
        try:
            if isinstance(value, str):
                value = value.strip().replace("MHz", "").replace("mhz", "").rstrip("Mm")
            return float(value)
        except (TypeError, ValueError):
            return float(default)

    @staticmethod
    def _compact_mhz(value):
        text = f"{float(value):.3f}".rstrip("0").rstrip(".")
        return text or "0"

    def _compact_range_text(self, start, end):
        return f"{self._compact_mhz(start)}-{self._compact_mhz(end)}\nMHz"

    def _normalize_band_fields(self, entry, index):
        defaults = self._default_band_config(index)
        start = self._coerce_float(
            entry.get("start_freq", entry.get("start", defaults["start_freq"])),
            defaults["start_freq"],
        )
        end = self._coerce_float(
            entry.get("end_freq", entry.get("end", defaults["end_freq"])),
            defaults["end_freq"],
        )
        if end <= start:
            start = defaults["start_freq"]
            end = defaults["end_freq"]

        mode = str(entry.get("mode", defaults["mode"])).strip().lower() or defaults["mode"]
        if mode not in {"manual", "auto"}:
            mode = defaults["mode"]

        total_time = max(
            0.0,
            self._coerce_float(
                entry.get("total_time", entry.get("scan_time", entry.get("period", defaults["total_time"]))),
                defaults["total_time"],
            ),
        )
        sample_time = max(
            0.0,
            self._coerce_float(
                entry.get("sample_time", entry.get("window_time", entry.get("duration", defaults["sample_time"]))),
                defaults["sample_time"],
            ),
        )
        interval = max(
            0.0,
            self._coerce_float(entry.get("interval", defaults["interval"]), defaults["interval"]),
        )

        name = str(entry.get("name", defaults["name"])).strip() or defaults["name"]
        return {
            **defaults,
            "name": name,
            "start_freq": round(start, 3),
            "end_freq": round(end, 3),
            "mode": mode,
            "total_time": round(total_time, 3),
            "sample_time": round(sample_time, 3),
            "interval": round(interval, 3),
        }

    def _load_config_file(self):
        try:
            generated_from_txt = False
            if not self.config_path.exists():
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

        bands = []
        partitions = []
        target_freqs = []
        for index, points in grouped_points.items():
            if not points:
                continue
            start, end = self.partitions[index]
            enabled_points = [point for point in points if point["enabled"]]
            target_freqs.extend(point["frequency"] for point in enabled_points)
            band_name = f"Band {index + 1}"
            band_points = sorted(points, key=lambda point: point["frequency"])
            band = {
                "partition": index + 1,
                "name": band_name,
                "range": f"{start:.3f}-{end:.3f}",
                "start_freq": float(start),
                "end_freq": float(end),
                "mode": "manual",
                "monitor_points": band_points,
                "total_time": float(self.SAMPLE_SECONDS),
                "sample_time": float(self.WINDOW_SECONDS),
                "interval": 0.0,
                "status": "configured",
            }
            bands.append(band)
            partitions.append(
                {
                    "partition": index + 1,
                    "name": band_name,
                    "range": f"{start:.3f}-{end:.3f}",
                    "start_freq": float(start),
                    "end_freq": float(end),
                    "mode": "manual",
                    "status": "configured",
                    "points": band_points,
                    "total_time": float(self.SAMPLE_SECONDS),
                    "sample_time": float(self.WINDOW_SECONDS),
                }
            )

        data = {
            "bands": bands,
            "partitions": partitions,
            "target_freqs": [f"{freq:.3f}M" for freq in sorted(set(target_freqs))],
        }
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

    def _band_indexes_for_frequency(self, frequency):
        try:
            freq = float(frequency)
        except (TypeError, ValueError):
            return []

        matches = []
        for index, config in self.configs.items():
            if not self._is_band_visible(index, config):
                continue
            try:
                start = float(config.get("start_freq", self.partitions[index][0]))
                end = float(config.get("end_freq", self.partitions[index][1]))
            except (TypeError, ValueError):
                continue
            if start <= freq < end:
                matches.append(index)
        return matches

    def _current_band_range(self):
        try:
            start = round(float(self.band_start_var.get()), 3)
            end = round(float(self.band_end_var.get()), 3)
            return start, end
        except (AttributeError, ValueError, TypeError):
            return self.partitions[self.selected_partition]

    def _is_band_visible(self, index, config=None):
        if config is None:
            config = self.configs.get(index, {})
        if not isinstance(config, dict):
            return False
        return str(config.get("status", "unconfigured")) != "unconfigured"

    def _visible_band_indexes(self):
        return [
            index
            for index in sorted(self.configs)
            if self._is_band_visible(index)
        ]

    def _is_full_band_auto_config(self, configs=None):
        configs = self.configs if configs is None else configs
        if not isinstance(configs, dict):
            return False
        for index, (expected_start, expected_end) in enumerate(self.partitions):
            config = configs.get(index, {})
            if not self._is_band_visible(index, config):
                return False
            try:
                start = float(config.get("start_freq"))
                end = float(config.get("end_freq"))
            except (TypeError, ValueError):
                return False
            if abs(start - expected_start) >= 0.0005 or abs(end - expected_end) >= 0.0005:
                return False
            if str(config.get("mode", "")).strip().lower() != "auto":
                return False
            if config.get("points"):
                return False
        return True

    def _load_full_band_preset(self):
        try:
            with self.FULL_BAND_PRESET_PATH.open("r", encoding="utf-8") as preset_file:
                data = json.load(preset_file)
        except (OSError, ValueError, TypeError) as error:
            raise RuntimeError(f"全频段预设读取失败：{error}") from error
        configs = self._parse_config_data(data)
        if not self._is_full_band_auto_config(configs):
            raise RuntimeError("全频段预设格式不正确，必须包含 118-136 MHz 的 9 个 auto 频段。")
        return configs

    def _load_custom_config_snapshot(self):
        try:
            with self.custom_config_path.open("r", encoding="utf-8") as config_file:
                data = json.load(config_file)
        except (OSError, ValueError, TypeError) as error:
            raise RuntimeError(f"上次自定义配置读取失败：{error}") from error
        configs = self._parse_config_data(data)
        if self._is_full_band_auto_config(configs):
            raise RuntimeError("自定义配置快照内容错误：不能是全频段自动轮询配置。")
        return configs

    def _write_custom_config_snapshot(self, configs=None):
        configs = self.configs if configs is None else configs
        if self._is_full_band_auto_config(configs):
            return
        data = self._serialize_config(configs)
        self.custom_config_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def _on_config_mode_selected(self, _event=None):
        selected_mode = str(self.config_mode_var.get()).strip()
        current_mode = (
            self.CONFIG_MODE_FULL_AUTO
            if self._is_full_band_auto_config()
            else self.CONFIG_MODE_CUSTOM
        )
        if selected_mode == self.CONFIG_MODE_CUSTOM:
            if current_mode == self.CONFIG_MODE_CUSTOM:
                self.status_label.configure(text="当前已是上次保存的自定义配置。")
                return
            if not self._frequency_config_action_allowed():
                self.config_mode_var.set(current_mode)
                return
            busy, reason = self._remote_is_busy()
            if busy:
                self.config_mode_var.set(current_mode)
                messagebox.showwarning("当前不能切换配置模式", reason, parent=self)
                return
            if not messagebox.askyesno(
                "恢复自定义配置",
                "将恢复上次保存的自定义频段和频点，并同步到香橙派。\n\n确定继续吗？",
                parent=self,
            ):
                self.config_mode_var.set(current_mode)
                return
            try:
                custom_configs = self._load_custom_config_snapshot()
            except RuntimeError as error:
                self.config_mode_var.set(current_mode)
                messagebox.showerror("自定义配置加载失败", str(error), parent=self)
                return

            previous_configs = copy.deepcopy(self.configs)
            self.configs = custom_configs
            self.selected_partition = self._visible_band_indexes()[0] if self._visible_band_indexes() else 0
            self.selected_monitor_frequency = None
            self.monitor_states.clear()
            self._reset_band_display_states()
            self._load_selected_partition()
            self._redraw_band()
            self._render_monitor_detail()
            self.monitor_panel.grid_remove()

            try:
                enabled_freqs = self._write_config_files()
            except Exception as error:
                self.configs = previous_configs
                self.config_mode_var.set(current_mode)
                self._load_selected_partition()
                self._redraw_band()
                messagebox.showerror(
                    "自定义配置保存失败",
                    f"本地配置文件写入失败：\n{error}",
                    parent=self,
                )
                return

            self.config_mode_var.set(self.CONFIG_MODE_CUSTOM)
            try:
                remote_url = self._sync_to_orangepi(enabled_freqs)
            except Exception as error:
                messagebox.showwarning(
                    "香橙派同步失败",
                    (
                        "上次自定义配置已恢复到本地，但没有同步到香橙派。\n"
                        f"{error}\n\n请检查连接后重新选择自定义配置。"
                    ),
                    parent=self,
                )
                self.status_label.configure(text="自定义配置已恢复到本地，等待重新同步香橙派。")
                return
            self.status_label.configure(
                text=f"已恢复上次自定义配置，并同步到香橙派 {remote_url}"
            )
            return
        if selected_mode != self.CONFIG_MODE_FULL_AUTO:
            self.config_mode_var.set(current_mode)
            return
        if not self._frequency_config_action_allowed():
            self.config_mode_var.set(current_mode)
            return

        busy, reason = self._remote_is_busy()
        if busy:
            self.config_mode_var.set(current_mode)
            messagebox.showwarning("当前不能切换配置模式", reason, parent=self)
            return
        if current_mode == self.CONFIG_MODE_FULL_AUTO:
            try:
                remote_url = self._sync_to_orangepi(self._enabled_frequencies())
            except Exception as error:
                messagebox.showwarning(
                    "香橙派同步失败",
                    f"当前已是全频段配置，但重新同步失败：\n{error}",
                    parent=self,
                )
                return
            self.status_label.configure(
                text=f"当前已是全频段自动轮询配置，并已重新同步香橙派 {remote_url}"
            )
            return
        if not messagebox.askyesno(
            "启用全频段自动轮询",
            (
                "将切换到 118-136 MHz 的 9 个 auto 频段。\n"
                "当前自定义配置会单独保留，切回自定义模式时自动恢复。\n"
                "每个频段默认总时长 5 秒、单次采集 1 秒，且不配置监测频点。\n\n"
                "确定继续吗？"
            ),
            parent=self,
        ):
            self.config_mode_var.set(current_mode)
            return

        try:
            self._write_custom_config_snapshot()
        except OSError as error:
            self.config_mode_var.set(current_mode)
            messagebox.showerror(
                "自定义配置备份失败",
                f"无法保存当前自定义配置，因此没有切换模式：\n{error}",
                parent=self,
            )
            return

        try:
            preset_configs = self._load_full_band_preset()
        except RuntimeError as error:
            self.config_mode_var.set(current_mode)
            messagebox.showerror("预设加载失败", str(error), parent=self)
            return

        previous_configs = copy.deepcopy(self.configs)
        self.configs = preset_configs
        self.selected_partition = 0
        self.selected_monitor_frequency = None
        self.monitor_states.clear()
        self._reset_band_display_states()
        self._load_selected_partition()
        self._redraw_band()
        self._render_monitor_detail()
        self.monitor_panel.grid_remove()

        try:
            enabled_freqs = self._write_config_files()
        except Exception as error:
            self.configs = previous_configs
            self.config_mode_var.set(current_mode)
            self._load_selected_partition()
            self._redraw_band()
            messagebox.showerror(
                "全频段配置保存失败",
                f"本地配置文件写入失败：\n{error}",
                parent=self,
            )
            return

        self.config_mode_var.set(self.CONFIG_MODE_FULL_AUTO)
        try:
            remote_url = self._sync_to_orangepi(enabled_freqs)
        except Exception as error:
            messagebox.showwarning(
                "香橙派同步失败",
                (
                    "全频段配置已保存到本地，但没有同步到香橙派。\n"
                    f"{error}\n\n请检查连接后先切到自定义配置，再重新选择全频段模式。"
                ),
                parent=self,
            )
            self.status_label.configure(text="全频段配置已保存到本地，等待重新同步香橙派。")
            return

        self.status_label.configure(
            text=f"已应用全频段自动轮询：9 个频段、0 个固定频点，并同步到香橙派 {remote_url}"
        )

    def _band_label_for_frequency(self, frequency_mhz, fallback="--"):
        try:
            freq = float(frequency_mhz)
        except (TypeError, ValueError):
            return str(fallback or "--")

        matches = []
        for index, config in self.configs.items():
            if not self._is_band_visible(index, config):
                continue
            try:
                start = float(config.get("start_freq", self.partitions[index][0]))
                end = float(config.get("end_freq", self.partitions[index][1]))
            except (TypeError, ValueError):
                continue
            if start <= freq < end:
                matches.append(f"{self._compact_mhz(start)}-{self._compact_mhz(end)} MHz")

        if matches:
            return " / ".join(matches)
        return str(fallback or f"{self._compact_mhz(freq)} MHz")

    def _parse_config_data(self, data):
        configs = self._build_initial_configs()
        entries = self._extract_config_entries(data)

        for entry in entries:
            index = self._partition_index_from_entry(entry)
            if index is None:
                continue

            meta = self._normalize_band_fields(entry, index)
            points = self._normalize_points(entry.get("points", []), meta["start_freq"], meta["end_freq"])
            if not points:
                points = self._normalize_points(
                    entry.get("monitor_points", entry.get("target_freqs", [])),
                    meta["start_freq"],
                    meta["end_freq"],
                )
            status = entry.get("status")
            if status not in self.STATUS_META:
                status = "configured"

            configs[index] = {**meta, "status": status, "points": points}

        return configs

    def _extract_config_entries(self, data):
        if isinstance(data, list):
            return [entry for entry in data if isinstance(entry, dict)]

        if not isinstance(data, dict):
            raise ValueError("配置文件根节点必须是对象或数组")

        bands = data.get("bands")
        if isinstance(bands, list):
            return [entry for entry in bands if isinstance(entry, dict)]
        if isinstance(bands, dict):
            return [
                {"range": band_range, "points": points}
                for band_range, points in bands.items()
            ]

        if isinstance(data.get("partitions"), list):
            return [entry for entry in data["partitions"] if isinstance(entry, dict)]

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

        if "band_index" in entry:
            try:
                index = int(entry["band_index"]) - 1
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

        if isinstance(raw_point, str):
            text = raw_point.strip().replace("MHz", "").replace("mhz", "").rstrip("Mm")
            try:
                return round(float(text), 3), True
            except ValueError:
                return None, True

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
            padding=(8, 5),
            font=("Microsoft YaHei UI", 9),
        )
        style.map("Primary.TButton", background=[("active", "#1557b0")])
        style.configure(
            "Danger.TButton",
            background="#ffffff",
            foreground="#dc2626",
            bordercolor="#ef4444",
            padding=(8, 5),
            font=("Microsoft YaHei UI", 9),
        )
        style.map("Danger.TButton", background=[("active", "#fee2e2")])
        style.configure("Ghost.TButton", padding=(8, 5), font=("Microsoft YaHei UI", 9))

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

        self.auto_open_frequency_check = ttk.Checkbutton(
            header,
            text="点击分区自动选择首个频点",
            variable=self.auto_open_frequency_var,
        )
        self.auto_open_frequency_check.grid(row=0, column=2, sticky="e", padx=(0, 12))

        ttk.Checkbutton(
            header,
            text="启用实时日志推送",
            variable=self.enable_realtime_stream_var,
            command=self._toggle_realtime_stream,
        ).grid(row=0, column=3, sticky="e", padx=(0, 12))

        self.reload_config_button = ttk.Button(
            header,
            text="重新加载配置",
            style="Ghost.TButton",
            command=self._reload_config_from_file,
        )
        self.reload_config_button.grid(row=0, column=4, sticky="e")

        ttk.Label(
            header,
            text="香橙派地址",
            style="Body.TLabel",
            font=("Microsoft YaHei UI", 10),
        ).grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Combobox(
            header,
            textvariable=self.control_url_var,
            values=self.control_url_choices,
            state="normal",
        ).grid(row=1, column=1, sticky="ew", padx=(0, 12), pady=(8, 0))

        nav = ttk.Frame(header, style="App.TFrame")
        nav.grid(row=2, column=0, columnspan=5, sticky="ew", pady=(12, 12))
        nav.columnconfigure(3, weight=1)

        ttk.Button(
            nav,
            text="运行控制",
            style="Primary.TButton",
            command=self._show_control_page,
        ).grid(row=0, column=0, sticky="w", padx=(0, 8))

        ttk.Button(
            nav,
            text="频段配置",
            style="Primary.TButton",
            command=self._show_frequency_page,
        ).grid(row=0, column=1, sticky="w", padx=(0, 8))

        ttk.Button(
            nav,
            text="报警记录",
            style="Danger.TButton",
            command=self._show_alarm_page,
        ).grid(row=0, column=2, sticky="w", padx=(0, 8))

        self.page_container = ttk.Frame(self, style="App.TFrame", padding=(22, 0, 22, 22))
        self.page_container.grid(row=1, column=0, sticky="nsew")
        self.page_container.columnconfigure(0, weight=1)
        self.page_container.rowconfigure(0, weight=1)

        self.control_page = ttk.Frame(self.page_container, style="App.TFrame")
        self.config_page = ttk.Frame(self.page_container, style="App.TFrame")
        self.alarm_page = ttk.Frame(self.page_container, style="App.TFrame")
        for page in (self.control_page, self.config_page, self.alarm_page):
            page.grid(row=0, column=0, sticky="nsew")

        self._build_control_page(self.control_page)
        self._build_frequency_page(self.config_page)
        self._build_alarm_page(self.alarm_page)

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

        self._show_control_page()

    def _build_frequency_page(self, parent):
        parent.columnconfigure(0, weight=1)
        parent.columnconfigure(1, weight=0)
        parent.rowconfigure(0, weight=1)

        left_panel = tk.Frame(
            parent,
            bg="#ffffff",
            highlightbackground="#cbd5e1",
            highlightthickness=1,
            bd=0,
        )
        left_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 22))
        left_panel.columnconfigure(0, weight=1)
        left_panel.rowconfigure(1, weight=1)

        title_bar = tk.Frame(left_panel, bg="#ffffff")
        title_bar.grid(row=0, column=0, sticky="ew", padx=22, pady=(22, 18))
        title_bar.columnconfigure(2, weight=1)

        tk.Label(
            title_bar,
            text="配置模式",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 17, "bold"),
        ).grid(row=0, column=0, sticky="w")

        self.config_mode_box = ttk.Combobox(
            title_bar,
            textvariable=self.config_mode_var,
            values=(self.CONFIG_MODE_CUSTOM, self.CONFIG_MODE_FULL_AUTO),
            state="readonly",
            width=30,
            font=("Microsoft YaHei UI", 10 ),
        )
        self.config_mode_box.grid(row=0, column=1, sticky="w", padx=(14, 4))
        self.config_mode_box.bind("<<ComboboxSelected>>", self._on_config_mode_selected)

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

        self._build_live_result_log(left_panel)

        self.config_panel = tk.Frame(
            parent,
            width=400,
            bg="#ffffff",
            highlightbackground="#cbd5e1",
            highlightthickness=1,
            bd=0,
        )
        self.config_panel.grid(row=0, column=1, sticky="ns")
        self.config_panel.grid_propagate(False)
        self.config_panel.columnconfigure(0, weight=1)
        self.config_panel.rowconfigure(0, weight=1)

        self.config_scroll_canvas = tk.Canvas(
            self.config_panel,
            bg="#ffffff",
            highlightthickness=0,
            bd=0,
        )
        self.config_scroll_canvas.grid(row=0, column=0, sticky="nsew")

        config_scrollbar = ttk.Scrollbar(
            self.config_panel,
            orient="vertical",
            command=self.config_scroll_canvas.yview,
        )
        config_scrollbar.grid(row=0, column=1, sticky="ns")
        self.config_scroll_canvas.configure(yscrollcommand=config_scrollbar.set)

        self.config_content = tk.Frame(self.config_scroll_canvas, bg="#ffffff")
        self.config_content_window = self.config_scroll_canvas.create_window(
            (0, 0),
            window=self.config_content,
            anchor="nw",
        )

        def _sync_config_region(_event=None):
            self.config_scroll_canvas.configure(scrollregion=self.config_scroll_canvas.bbox("all"))

        def _sync_config_width(event):
            self.config_scroll_canvas.itemconfigure(self.config_content_window, width=event.width)

        def _scroll_config(event):
            delta = -1 if event.delta > 0 else 1
            self.config_scroll_canvas.yview_scroll(delta * 3, "units")
            return "break"

        def _bind_config_wheel(_event=None):
            self.config_scroll_canvas.bind_all("<MouseWheel>", _scroll_config)

        def _unbind_config_wheel(_event=None):
            self.config_scroll_canvas.unbind_all("<MouseWheel>")

        self.config_content.bind("<Configure>", _sync_config_region)
        self.config_scroll_canvas.bind("<Configure>", _sync_config_width)
        self.config_scroll_canvas.bind("<Enter>", _bind_config_wheel)
        self.config_scroll_canvas.bind("<Leave>", _unbind_config_wheel)
        self.config_content.bind("<Enter>", _bind_config_wheel)
        self.config_content.bind("<Leave>", _unbind_config_wheel)

        self._build_config_panel()

    def _build_alarm_page(self, parent):
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(0, weight=1)

        wrapper = tk.Frame(parent, bg="#f7f9fc")
        wrapper.grid(row=0, column=0, sticky="nsew")
        wrapper.columnconfigure(0, weight=1)
        wrapper.rowconfigure(0, weight=1)

        self._build_alarm_info_panel(wrapper, row=0)

    def _build_control_page(self, parent):
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(0, weight=1)

        shell = tk.Frame(
            parent,
            bg="#ffffff",
            highlightbackground="#cbd5e1",
            highlightthickness=1,
            bd=0,
        )
        shell.grid(row=0, column=0, sticky="nsew")
        shell.columnconfigure(0, weight=1)
        shell.rowconfigure(1, weight=1)

        header = tk.Frame(shell, bg="#ffffff")
        header.grid(row=0, column=0, sticky="ew", padx=24, pady=(20, 10))
        header.columnconfigure(0, weight=1)

        tk.Label(
            header,
            text="运行控制",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 18, "bold"),
        ).grid(row=0, column=0, sticky="w")

        tk.Label(
            header,
            text="启动 / 暂停 / 恢复 / 停止 / 清空都在这里，频段保存仍在频段配置页。",
            bg="#ffffff",
            fg="#475569",
            font=("Microsoft YaHei UI", 9),
        ).grid(row=1, column=0, sticky="w", pady=(6, 0))

        body = tk.Frame(shell, bg="#ffffff")
        body.grid(row=1, column=0, sticky="nsew", padx=24, pady=(0, 16))
        body.columnconfigure(0, weight=0)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        left = tk.Frame(body, bg="#ffffff", highlightbackground="#cbd5e1", highlightthickness=1, bd=0)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 18))
        left.columnconfigure(0, weight=1)

        tk.Label(
            left,
            text="香橙派连接",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 13, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(14, 6))

        ttk.Label(left, text="当前地址").grid(row=1, column=0, sticky="w", padx=16, pady=(0, 4))
        ttk.Label(
            left,
            textvariable=self.control_url_var,
            background="#ffffff",
            foreground="#0f172a",
            wraplength=320,
            justify="left",
        ).grid(row=2, column=0, sticky="ew", padx=16)

        ttk.Label(left, text="Token").grid(row=3, column=0, sticky="w", padx=16, pady=(10, 4))
        ttk.Entry(left, textvariable=self.control_token_var, width=18, show="*").grid(
            row=4,
            column=0,
            sticky="ew",
            padx=16,
        )

        button_box = tk.Frame(left, bg="#ffffff")
        button_box.grid(row=5, column=0, sticky="ew", padx=16, pady=(14, 10))
        button_box.columnconfigure(0, weight=1)
        button_box.columnconfigure(1, weight=1)

        self.control_service_button = ttk.Button(
            button_box,
            text="启动香橙派服务",
            style="Primary.TButton",
            command=self.start_orangepi_service,
        )
        self.control_service_button.grid(row=0, column=0, sticky="ew", padx=(0, 8), pady=(0, 8))

        self.control_refresh_button = ttk.Button(
            button_box,
            text="连接/刷新",
            style="Ghost.TButton",
            command=self.refresh_control_status,
        )
        self.control_refresh_button.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=(0, 8))

        self.control_start_button = ttk.Button(
            button_box,
            text="启动监测",
            style="Primary.TButton",
            command=self.start_monitor,
        )
        self.control_start_button.grid(row=1, column=0, sticky="ew", padx=(0, 8), pady=(0, 8))

        self.control_pause_button = ttk.Button(
            button_box,
            text="暂停采集",
            style="Danger.TButton",
            command=self.stop_capture_only,
        )
        self.control_pause_button.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=(0, 8))

        self.control_resume_button = ttk.Button(
            button_box,
            text="恢复采集",
            style="Primary.TButton",
            command=self.start_capture_only,
        )
        self.control_resume_button.grid(row=2, column=0, sticky="ew", padx=(0, 8), pady=(0, 8))

        self.control_stop_button = ttk.Button(
            button_box,
            text="全部停止",
            style="Danger.TButton",
            command=self.stop_monitor,
        )
        self.control_stop_button.grid(row=2, column=1, sticky="ew", padx=(8, 0), pady=(0, 8))

        self.control_clear_button = ttk.Button(
            button_box,
            text="清空历史",
            style="Ghost.TButton",
            command=self.clear_runtime_data,
        )
        self.control_clear_button.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 8))

        self.control_buttons = [
            self.control_service_button,
            self.control_refresh_button,
            self.control_start_button,
            self.control_pause_button,
            self.control_resume_button,
            self.control_stop_button,
            self.control_clear_button,
        ]

        ttk.Separator(left, orient="horizontal").grid(row=6, column=0, sticky="ew", padx=16, pady=(8, 12))

        ttk.Label(
            left,
            textvariable=self.control_state_var,
            foreground="#0f766e",
            wraplength=340,
            font=("Microsoft YaHei UI", 10, "bold"),
        ).grid(row=7, column=0, sticky="ew", padx=16)

        ttk.Label(
            left,
            textvariable=self.control_operation_var,
            foreground="#334155",
            wraplength=340,
            font=("Microsoft YaHei UI", 9),
        ).grid(row=8, column=0, sticky="ew", padx=16, pady=(8, 14))

        right = tk.Frame(body, bg="#ffffff", highlightbackground="#cbd5e1", highlightthickness=1, bd=0)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(2, weight=1)

        tk.Label(
            right,
            text="运行状态",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 13, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(14, 6))

        self.control_summary_label = tk.Label(
            right,
            textvariable=self.control_summary_var,
            bg="#ffffff",
            fg="#475569",
            font=("Microsoft YaHei UI", 10),
            justify="left",
            anchor="w",
            wraplength=620,
        )
        self.control_summary_label.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 10))

        tree_frame = tk.Frame(right, bg="#ffffff", highlightbackground="#cbd5e1", highlightthickness=1, bd=0)
        tree_frame.grid(row=2, column=0, sticky="nsew", padx=16, pady=(0, 10))
        tree_frame.columnconfigure(0, weight=1)
        tree_frame.rowconfigure(0, weight=1)

        self.control_status_tree = ttk.Treeview(tree_frame, columns=("key", "value"), show="headings", height=11)
        self.control_status_tree.heading("key", text="项目")
        self.control_status_tree.heading("value", text="值")
        self.control_status_tree.column("key", width=180, anchor="w", stretch=False)
        self.control_status_tree.column("value", width=520, anchor="w", stretch=True)
        self.control_status_tree.grid(row=0, column=0, sticky="nsew")
        tree_scrollbar = ttk.Scrollbar(tree_frame, orient="vertical", command=self.control_status_tree.yview)
        tree_scrollbar.grid(row=0, column=1, sticky="ns")
        self.control_status_tree.configure(yscrollcommand=tree_scrollbar.set)

        log_frame = tk.Frame(right, bg="#ffffff")
        log_frame.grid(row=3, column=0, sticky="nsew", padx=16, pady=(0, 14))
        log_frame.columnconfigure(0, weight=1)

        tk.Label(
            log_frame,
            text="日志摘要",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))

        self.control_log_text = tk.Text(
            log_frame,
            height=8,
            font=("Consolas", 10),
            wrap="none",
            bg="#0f172a",
            fg="#e5e7eb",
            insertbackground="#e5e7eb",
            relief="flat",
            padx=10,
            pady=8,
        )
        self.control_log_text.grid(row=1, column=0, sticky="nsew")
        log_scrollbar = ttk.Scrollbar(log_frame, orient="vertical", command=self.control_log_text.yview)
        log_scrollbar.grid(row=1, column=1, sticky="ns")
        self.control_log_text.configure(yscrollcommand=log_scrollbar.set)
        self.control_log_text.insert("1.0", "等待香橙派状态...\n")

    def _build_live_result_log(self, parent):
        panel = tk.Frame(
            parent,
            bg="#ffffff",
            highlightbackground="#cbd5e1",
            highlightthickness=1,
            bd=0,
        )
        panel.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 18))
        panel.columnconfigure(0, weight=1)

        tk.Label(
            panel,
            text="实时检测日志",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 13, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 6))

        log_frame = tk.Frame(panel, bg="#ffffff")
        log_frame.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 14))
        log_frame.columnconfigure(0, weight=1)

        self.live_result_text = tk.Text(
            log_frame,
            height=8,
            font=("Consolas", 10),
            wrap="none",
            bg="#0f172a",
            fg="#e5e7eb",
            insertbackground="#e5e7eb",
            relief="flat",
            padx=10,
            pady=8,
        )
        self.live_result_text.grid(row=0, column=0, sticky="ew")
        self.live_result_text.tag_configure("normal", foreground="#e5e7eb")
        self.live_result_text.tag_configure("alarm", foreground="#f87171")
        scrollbar = ttk.Scrollbar(log_frame, orient="vertical", command=self.live_result_text.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.live_result_text.configure(yscrollcommand=scrollbar.set)
        self._append_live_result_log("时间戳：频段：频点：状态")

    def _build_legend(self, parent):
        tk.Label(
            parent,
            text="状态说明：",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=(0, 22))

        entries = [
            ("idle", "灰色：未检测"),
            ("normal", "绿色：正常"),
            ("alarm", "红色：报警"),
        ]
        for column, (status, text) in enumerate(entries, start=1):
            meta = self.BAND_DISPLAY_META[status]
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

    @staticmethod
    def _control_operation_message(label, elapsed):
        hints = {
            "启动监测": "正在启动：会加载并预热 YAMNet，通常需要几十秒。",
            "恢复采集": "正在恢复采集：只启动 RTL-SDR，不重启 YAMNet。",
            "暂停采集": "正在暂停采集：pipeline/YAMNet 会继续保持运行。",
            "停止监测": "正在停止所有进程。",
            "清空历史": "正在停止进程并清空 IQ/WAV/CSV/日志。",
            "启动香橙派服务": "正在通过 SSH/SFTP 启动 8787 控制服务。",
        }
        hint = hints.get(label, f"正在执行：{label}")
        return f"{hint} 已等待 {elapsed} 秒。"

    def _update_control_operation_clock(self):
        if self.control_busy and self.control_current_operation and self.control_operation_started:
            elapsed = int(time.time() - self.control_operation_started)
            self.control_operation_var.set(self._control_operation_message(self.control_current_operation, elapsed))
        self.after(1000, self._update_control_operation_clock)

    def _selected_control_url(self):
        text = normalize_control_url(self.control_url_var.get())
        return text or default_control_url()

    def _orange_pi_host(self):
        text = self._selected_control_url()
        if "://" in text:
            text = text.split("://", 1)[1]
        return text.split("/", 1)[0].split(":", 1)[0].strip()

    def _set_control_button_state(self, widget, enabled):
        widget.configure(state="normal" if enabled and not self.control_busy else "disabled")

    def _normalize_status_payload(self, status):
        if not isinstance(status, dict):
            return {}
        nested = status.get("status")
        if isinstance(nested, dict):
            return nested
        return status

    def _status_counts(self, status):
        payload = self._normalize_status_payload(status)
        counts = payload.get("counts", {})
        if isinstance(counts, dict) and counts:
            return counts
        fallback_keys = (
            "iq_files",
            "part_files",
            "capture_rows",
            "pipeline_rows",
            "alarm_rows",
            "cross_rows",
            "unknown_rows",
            "event_rows",
            "processed_iq_files",
            "complete_iq_since_pipeline_start",
            "pending_iq_files",
            "latest_processed_iq_file",
            "latest_pending_iq_file",
            "pipeline_started_at",
        )
        fallback = {}
        for key in fallback_keys:
            if key in payload:
                fallback[key] = payload.get(key)
        return fallback

    @staticmethod
    def _count_text(value):
        if value is None or value == "":
            return "-"
        return str(value)

    def _apply_control_state(self, state, status=None):
        payload = self._normalize_status_payload(status if isinstance(status, dict) else {})
        processes = payload.get("processes", {}) if isinstance(payload, dict) else {}
        pipeline_running = bool(processes.get("pipeline", {}).get("running"))
        capture_running = bool(processes.get("capture", {}).get("running"))
        can_start = state == "STOPPED" and not self.control_busy
        can_pause = pipeline_running and capture_running and not self.control_busy
        can_resume = pipeline_running and not capture_running and not self.control_busy
        can_stop = state not in {"STOPPED"} or self.control_busy
        can_clear = state in {"STOPPED", "PAUSED_CAPTURE", "ERROR_DISK_FULL", "ERROR_PARTIAL"} and not self.control_busy
        can_busy = not self.control_busy
        self._set_control_button_state(self.control_service_button, can_busy)
        self._set_control_button_state(self.control_refresh_button, True)
        self._set_control_button_state(self.control_start_button, can_start)
        self._set_control_button_state(self.control_pause_button, can_pause)
        self._set_control_button_state(self.control_resume_button, can_resume)
        self._set_control_button_state(self.control_stop_button, can_stop)
        self._set_control_button_state(self.control_clear_button, can_clear)

    def _control_state_from_status(self, status):
        payload = self._normalize_status_payload(status)
        processes = payload.get("processes", {})
        counts = self._status_counts(payload)
        disk = payload.get("disk", {})
        operation = payload.get("operation", {})
        running = {name: bool(processes.get(name, {}).get("running")) for name in ("cloud", "pipeline", "capture")}
        machine_state = str(payload.get("machine_state") or "UNKNOWN").upper()
        capture_rows = counts.get("capture_rows", "未知") if isinstance(counts, dict) else "未知"
        processed_iq = counts.get("processed_iq_files", "未知") if isinstance(counts, dict) else "未知"
        pending_iq = counts.get("pending_iq_files", "未知") if isinstance(counts, dict) else "未知"
        disk_used = float(disk.get("used_percent", 0) or 0)
        disk_free = float(disk.get("free_gb", 999) or 999)

        if disk_used >= 95 or disk_free < 1:
            return (
                "ERROR_DISK_FULL",
                f"磁盘空间不足：已用 {disk_used:.1f}%，剩余 {disk_free:.2f} GB。",
                "请先点“清空历史”，当前禁止启动/恢复采集。",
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

    def _render_control_status(self, status):
        if not hasattr(self, "control_state_var"):
            return
        payload = self._normalize_status_payload(status if isinstance(status, dict) else {})
        state, description, action = self._control_state_from_status(payload)
        counts = self._status_counts(payload)
        capture_rows = self._count_text(counts.get("capture_rows"))
        processed_iq = self._count_text(counts.get("processed_iq_files"))
        pending_iq = self._count_text(counts.get("pending_iq_files"))
        self.control_state_var.set(f"{state} | 刷新 {time.strftime('%H:%M:%S')}")
        self.control_summary_var.set(
            f"当前状态：{state}\n"
            f"{description}\n"
            f"计数：采集 {capture_rows} 段，已处理 IQ {processed_iq} 个，待处理 {pending_iq} 个。\n"
            f"推荐操作：{action}"
        )

        operation = payload.get("operation", {}) if isinstance(payload, dict) else {}
        if operation.get("running"):
            kind = operation.get("kind", "operation")
            elapsed = operation.get("elapsed_sec", 0)
            if kind == "start":
                self.control_operation_var.set(f"远端正在后台启动/预热，已等待 {elapsed} 秒。")
            else:
                self.control_operation_var.set(f"远端正在执行 {kind}，已等待 {elapsed} 秒。")
        else:
            result = operation.get("result") if isinstance(operation, dict) else None
            if isinstance(result, dict):
                self.control_operation_var.set(
                    f"上次后台任务完成：returncode={result.get('returncode')}，耗时 {operation.get('elapsed_sec', 0)} 秒。"
                )
            elif self.control_busy and self.control_current_operation:
                elapsed = int(time.time() - self.control_operation_started)
                self.control_operation_var.set(self._control_operation_message(self.control_current_operation, elapsed))
            else:
                self.control_operation_var.set("空闲")

        self._apply_control_state(state, payload)

        if self.control_waiting_for_remote_start and state == "RUNNING":
            elapsed = int(time.time() - self.control_operation_started) if self.control_operation_started else 0
            self.control_busy = False
            self.control_current_operation = ""
            self.control_operation_started = 0.0
            self.control_waiting_for_remote_start = False
            self.control_operation_var.set(f"启动监测已完成，已等待 {elapsed} 秒。")
            self._apply_control_state(state, payload)

        if self.control_status_tree is not None and self.control_status_tree.winfo_exists():
            self.control_status_tree.delete(*self.control_status_tree.get_children())
            processes = payload.get("processes", {}) if isinstance(payload, dict) else {}
            counts = self._status_counts(payload) if isinstance(payload, dict) else {}
            disk = payload.get("disk", {}) if isinstance(payload, dict) else {}
            operation = payload.get("operation", {}) if isinstance(payload, dict) else {}
            rows = [
                ("状态机", state),
                ("推荐操作", action),
            ]
            for name in ("cloud", "pipeline", "capture"):
                proc = processes.get(name, {})
                rows.append((name, f"{'RUNNING' if proc.get('running') else 'STOPPED'} pid={proc.get('pid', '')}"))
            for key, value in counts.items():
                rows.append((key, str(value)))
            if disk:
                rows.append(("disk_used_percent", f"{disk.get('used_percent')}%"))
                rows.append(("disk_free_gb", str(disk.get("free_gb"))))
            if operation:
                rows.append(("operation_running", str(operation.get("running"))))
                rows.append(("operation_kind", str(operation.get("kind", ""))))
                rows.append(("operation_elapsed_sec", str(operation.get("elapsed_sec", 0))))
            for key, value in rows:
                self.control_status_tree.insert("", "end", values=(key, value))

        if self.control_log_text is not None and self.control_log_text.winfo_exists():
            logs = status.get("logs", {}) if isinstance(status, dict) else {}
            if isinstance(logs, dict) and logs:
                text = (
                    "---- Pipeline ----\n"
                    + logs.get("pipeline", "")
                    + "\n\n---- Capture ----\n"
                    + logs.get("capture", "")
                    + "\n\n---- Cloud ----\n"
                    + logs.get("cloud", "")
                )
            else:
                text = "---- 状态摘要 ----\n"
                processes = status.get("processes", {}) if isinstance(status, dict) else {}
                counts = status.get("counts", {}) if isinstance(status, dict) else {}
                text += f"state={state}\n"
                text += f"processes={ {name: bool(processes.get(name, {}).get('running')) for name in ('cloud', 'pipeline', 'capture')} }\n"
                text += f"counts={counts}\n"
                if isinstance(status, dict) and status.get("result_logs"):
                    text += "\n---- 结果日志 ----\n"
                    for item in list(status.get("result_logs", []))[-10:]:
                        if isinstance(item, dict):
                            timestamp = self._format_result_time(item.get("time", ""))
                            text += f"{timestamp} | {item.get('band','')} | {item.get('frequency_mhz','')} MHz | {item.get('status_text','')}\n"
            self.control_log_text.delete("1.0", "end")
            self.control_log_text.insert("1.0", text.strip() + "\n")

    def _run_control_task(self, label, work):
        if self.control_busy:
            messagebox.showinfo("正在执行中", f"当前正在执行：{self.control_current_operation}")
            return
        self.control_busy = True
        self.control_current_operation = label
        self.control_operation_started = time.time()
        self.control_waiting_for_remote_start = False
        self.control_operation_var.set(self._control_operation_message(label, 0))
        self._apply_control_state("BUSY")

        def worker():
            result = None
            error = None
            try:
                result = work()
            except Exception as exc:
                error = exc
                result = {"ok": False, "error": str(exc)}

            def finish():
                keep_waiting = False
                if isinstance(result, dict) and isinstance(result.get("status"), dict):
                    self.latest_realtime_status = result["status"]
                    self._render_control_status(result["status"])
                else:
                    self._render_control_status(self.latest_realtime_status or {})
                if label == "启动监测":
                    current_status = self.latest_realtime_status or {}
                    state, _description, _action = self._control_state_from_status(current_status if isinstance(current_status, dict) else {})
                    if state != "RUNNING":
                        keep_waiting = True
                        self.control_waiting_for_remote_start = True
                        self.control_operation_var.set(self._control_operation_message(label, int(time.time() - self.control_operation_started)))
                        self._apply_control_state("BUSY", current_status)
                    else:
                        self.control_waiting_for_remote_start = False
                        elapsed = int(time.time() - self.control_operation_started) if self.control_operation_started else 0
                        self.control_busy = False
                        self.control_current_operation = ""
                        self.control_operation_started = 0.0
                        self.control_operation_var.set(f"启动监测已完成，已等待 {elapsed} 秒。")
                        self._apply_control_state(state, current_status)
                if not keep_waiting and label != "启动监测":
                    self.control_busy = False
                    self.control_current_operation = ""
                    self.control_operation_started = 0.0
                    if label in {"停止监测", "暂停采集", "恢复采集"}:
                        self.after(600, self.refresh_control_status)
                if error is not None:
                    self.status_label.configure(text=f"{label} 失败：{error}")
                elif isinstance(result, dict) and result.get("ok") is False:
                    self.status_label.configure(text=f"{label} 失败：{result.get('error', '未知错误')}")
                else:
                    if label == "启动监测" and keep_waiting:
                        self.status_label.configure(text="启动监测已提交，正在等待香橙派完成启动。")
                    else:
                        self.status_label.configure(text=f"{label} 完成。")

            self.after(0, finish)

        threading.Thread(target=worker, daemon=True).start()

    def refresh_control_status(self):
        def worker():
            try:
                payload = self._request_json("/api/status", timeout=15)
                status = payload.get("status", payload) if isinstance(payload, dict) else payload
                if isinstance(status, dict):
                    self.after(0, lambda status=status: self._apply_refreshed_status(status))
            except Exception as error:
                self.after(0, lambda error=error: self.status_label.configure(text=f"刷新状态失败：{error}"))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_refreshed_status(self, status):
        self.latest_realtime_status = status
        self._render_control_status(status)

    def start_orangepi_service(self):
        def work():
            host = self._orange_pi_host()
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
            return self._request_json("/api/status?logs=0", timeout=10)

        self._run_control_task("启动香橙派服务", work)

    def save_remote_config(self):
        self._save_selected_partition()

    def start_monitor(self):
        if self.latest_realtime_status:
            state, _description, action = self._control_state_from_status(self.latest_realtime_status)
            if state == "ERROR_DISK_FULL":
                messagebox.showwarning("磁盘空间不足", action, parent=self)
                return
            if state != "STOPPED":
                messagebox.showinfo("当前不能启动", f"当前状态：{state}\n{action}", parent=self)
                return
            processes = self.latest_realtime_status.get("processes", {})
            pipeline_running = bool(processes.get("pipeline", {}).get("running"))
            capture_running = bool(processes.get("capture", {}).get("running"))
            if pipeline_running and not capture_running:
                messagebox.showinfo("请用恢复采集", "pipeline/YAMNet 还在运行。\n暂停后继续请点“恢复采集”，不要点“启动监测”。", parent=self)
                return
            if pipeline_running and capture_running:
                messagebox.showinfo("已经在运行", "监测已经在运行中，不需要重复启动。", parent=self)
                return

        self._reset_band_display_states()
        self._redraw_band()
        self.control_summary_var.set("正在启动监测：这一步会预热 YAMNet，可能等待几十秒。")

        def work():
            self._client().call("/api/start", method="POST", data={}, timeout=260)
            return self._request_json("/api/status", timeout=30)

        self._run_control_task("启动监测", work)

    def stop_monitor(self):
        self.control_summary_var.set("正在停止全部进程。")

        def work():
            return self._client().call("/api/stop", method="POST", data={}, timeout=120)

        self._run_control_task("停止监测", work)

    def stop_capture_only(self):
        if self.latest_realtime_status:
            state, _description, action = self._control_state_from_status(self.latest_realtime_status)
            if state != "RUNNING":
                messagebox.showinfo("当前不能暂停采集", f"当前状态：{state}\n{action}", parent=self)
                return
        self.control_summary_var.set("正在暂停采集：pipeline/YAMNet 会继续运行，等处理追平后可以恢复采集。")

        def work():
            return self._client().call("/api/stop-capture", method="POST", data={}, timeout=8)

        self._run_control_task("暂停采集", work)

    def start_capture_only(self):
        if self.latest_realtime_status:
            state, _description, action = self._control_state_from_status(self.latest_realtime_status)
            if state == "ERROR_DISK_FULL":
                messagebox.showwarning("磁盘空间不足", action, parent=self)
                return
            if state != "PAUSED_CAPTURE":
                messagebox.showinfo("当前不能恢复采集", f"当前状态：{state}\n{action}", parent=self)
                return
        self.control_summary_var.set("正在恢复采集：只启动 RTL-SDR，不重启 YAMNet。")

        def work():
            return self._client().call("/api/start-capture", method="POST", data={}, timeout=90)

        self._run_control_task("恢复采集", work)

    def clear_runtime_data(self):
        if not messagebox.askyesno(
            "确认清空",
            "会停止监测并删除历史 IQ/WAV/CSV/日志/报警事件。\n代码和模型不会删除。\n\n确定从零开始吗？",
            parent=self,
        ):
            return

        def work():
            self._client().call("/api/clear-runtime", method="POST", data={}, timeout=180)
            return self._request_json("/api/status", timeout=30)

        self._run_control_task("清空历史", work)

    def _build_config_panel(self):
        panel = self.config_content if hasattr(self, "config_content") else self.config_panel
        for child in panel.winfo_children():
            child.destroy()

        current = self.configs.get(self.selected_partition, self._default_band_config(self.selected_partition))
        start = float(current.get("start_freq", self.partitions[self.selected_partition][0]))
        end = float(current.get("end_freq", self.partitions[self.selected_partition][1]))
        title = tk.Label(
            panel,
            text=f"配置 {start:.3f}-{end:.3f} MHz",
            bg="#ffffff",
            fg="#1d6fd8",
            font=("Microsoft YaHei UI", 14, "bold"),
        )
        title.grid(row=0, column=0, sticky="w", padx=24, pady=(20, 8))

        hint = tk.Label(
            panel,
            text="可配置频段起止、模式和采集时间；手动模式下填写监测频点，自动模式可留空。",
            bg="#ffffff",
            fg="#475569",
            font=("Microsoft YaHei UI", 9),
            wraplength=360,
            justify="left",
        )
        hint.grid(row=1, column=0, sticky="w", padx=24)

        band_actions = tk.Frame(panel, bg="#ffffff")
        band_actions.grid(row=2, column=0, sticky="w", padx=24, pady=(10, 4))
        band_actions.columnconfigure(0, weight=1, uniform="band_actions")
        band_actions.columnconfigure(1, weight=1, uniform="band_actions")

        ttk.Button(
        band_actions,
        text="新增频段",
        style="Primary.TButton",
        width=8,
        command=self._add_band,
    ).grid(row=0, column=0, sticky="w", padx=(0, 6))

        ttk.Button(
            band_actions,
            text="删除频段",
            style="Danger.TButton",
            command=self._delete_band,
        ).grid(row=0, column=1, sticky="w", padx=(6, 0))

        band_area = tk.Frame(panel, bg="#ffffff")
        band_area.grid(row=3, column=0, sticky="w", padx=24, pady=(18, 10))
        for column in range(6):
            band_area.columnconfigure(column, weight=0)

        self.band_start_var = tk.StringVar(value=f"{float(current.get('start_freq', start)):.3f}")
        self.band_end_var = tk.StringVar(value=f"{float(current.get('end_freq', end)):.3f}")
        self.band_mode_var = tk.StringVar(value=str(current.get("mode", "manual")))
        self.band_total_time_var = tk.StringVar(value=f"{float(current.get('total_time', self.SAMPLE_SECONDS)):.1f}")
        self.band_sample_time_var = tk.StringVar(value=f"{float(current.get('sample_time', self.WINDOW_SECONDS)):.1f}")

        tk.Label(
            band_area,
            text="起始频率",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 9),
        ).grid(row=0, column=0, sticky="w")
        ttk.Entry(band_area, textvariable=self.band_start_var, width=10).grid(row=1, column=0, sticky="ew", padx=(0, 12))
        tk.Label(
            band_area,
            text="MHz",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 9),
        ).grid(row=1, column=1, sticky="w", padx=(0, 12))

        tk.Label(
            band_area,
            text="终止频率",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 9),
        ).grid(row=0, column=2, sticky="w")
        ttk.Entry(band_area, textvariable=self.band_end_var, width=10).grid(row=1, column=2, sticky="ew", padx=(0, 12))
        tk.Label(
            band_area,
            text="MHz",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 9),
        ).grid(row=1, column=3, sticky="w", padx=(0, 12))

        tk.Label(
            band_area,
            text="模式",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 9),
        ).grid(row=0, column=4, sticky="w")
        mode_box = ttk.Combobox(
            band_area,
            textvariable=self.band_mode_var,
            values=("manual", "auto"),
            state="readonly",
            width=10,
        )
        mode_box.grid(row=1, column=4, sticky="ew", padx=(0, 12))
        mode_box.bind("<<ComboboxSelected>>", lambda _event: self._update_count_label())

        tk.Label(
            band_area,
            text="总时长 / 单次采集",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 9),
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(14, 0))
        ttk.Entry(band_area, textvariable=self.band_total_time_var, width=10).grid(row=3, column=0, sticky="ew", padx=(0, 12), pady=(4, 0))
        ttk.Entry(band_area, textvariable=self.band_sample_time_var, width=10).grid(row=3, column=2, sticky="ew", padx=(0, 12), pady=(4, 0))
        tk.Label(
            band_area,
            text="秒",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 9),
        ).grid(row=3, column=1, sticky="w", pady=(4, 0))
        tk.Label(
            band_area,
            text="秒",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 9),
        ).grid(row=3, column=3, sticky="w", pady=(4, 0))

        add_area = tk.Frame(panel, bg="#ffffff")
        add_area.grid(row=4, column=0, sticky="ew", padx=24, pady=(20, 18))
        add_area.columnconfigure(0, weight=0)
        add_area.columnconfigure(1, weight=0)
        add_area.columnconfigure(2, weight=0)

        tk.Label(
            add_area,
            text="新增频点",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 9, "bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))

        self.frequency_var = tk.StringVar(value=f"{start + 0.100:.3f}")
        frequency_input = ttk.Spinbox(
            add_area,
            from_=start,
            to=end - 0.025,
            increment=0.025,
            textvariable=self.frequency_var,
            width=11,
            format="%.3f",
        )
        frequency_input.grid(row=1, column=0, sticky="w")

        tk.Label(
            add_area,
            text="MHz",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 9),
        ).grid(row=1, column=1, sticky="w", padx=(8, 14))

        ttk.Button(
            add_area,
            text="添加频点",
            style="Primary.TButton",
            width=9,
            command=self._add_frequency,
        ).grid(row=1, column=2, sticky="w", pady=(8, 14))

        actions = tk.Frame(panel, bg="#ffffff")
        actions.grid(row=5, column=0, sticky="w", padx=24, pady=(4, 12))
        for column in range(3):
            actions.columnconfigure(column, weight=0)

        ttk.Button(
            actions,
            text="清空",
            style="Danger.TButton",
            command=self._clear_points,
        ).grid(row=0, column=0, sticky="w", padx=(0, 6))

        ttk.Button(
            actions,
            text="保存",
            style="Primary.TButton",
            command=self._save_selected_partition,
        ).grid(row=0, column=1, sticky="w", padx=6)

        ttk.Button(
            actions,
            text="取消",
            style="Ghost.TButton",
            command=self._load_selected_partition,
        ).grid(row=0, column=2, sticky="w", padx=(6, 0))

        ttk.Separator(panel, orient="horizontal").grid(
            row=6, column=0, sticky="ew", padx=24, pady=(4, 18)
        )

        list_header = tk.Label(
            panel,
            text="频点列表（勾选启用）",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        list_header.grid(row=7, column=0, sticky="w", padx=24, pady=(0, 6))

        self.point_list = tk.Frame(panel, bg="#ffffff", highlightbackground="#cbd5e1", highlightthickness=1)
        self.point_list.grid(row=8, column=0, sticky="ew", padx=24)
        self.point_list.columnconfigure(0, weight=1)

        self.count_label = tk.Label(
            panel,
            text="",
            bg="#ffffff",
            fg="#111827",
            font=("Microsoft YaHei UI", 9),
        )
        self.count_label.grid(row=9, column=0, sticky="w", padx=24, pady=(12, 0))

        self.config_lock_label = tk.Label(
            panel,
            text="采集运行中，频段配置已锁定。请先暂停采集再修改。",
            bg="#fff7ed",
            fg="#c2410c",
            font=("Microsoft YaHei UI", 9, "bold"),
            justify="left",
            wraplength=350,
        )
        self.config_lock_label.grid(row=10, column=0, sticky="ew", padx=24, pady=(14, 8))
        self.config_lock_label.grid_remove()

    def _build_alarm_info_panel(self, parent, row):
        panel = tk.Frame(parent, bg="#ffffff")
        self.alarm_panel = panel
        panel.grid(row=row, column=0, sticky="ew", padx=24)
        panel.columnconfigure(0, weight=1)

        header = tk.Frame(panel, bg="#ffffff")
        header.grid(row=0, column=0, sticky="w")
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
        ).grid(row=0, column=2, sticky="e", padx=(140, 0))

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

    def _scroll_config_to_top(self):
        self._show_frequency_page()

    def _scroll_to_alarm_records(self):
        self._show_alarm_page()

    def _show_page(self, name):
        page = getattr(self, f"{name}_page", None)
        if page is not None:
            page.tkraise()

    def _show_control_page(self):
        self._show_page("control")

    def _show_frequency_page(self):
        self._show_page("config")

    def _show_alarm_page(self):
        self._show_page("alarm")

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
                f"{item.get('round_id', '')}:"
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
                if self._alarm_artifact_iq_path(event_dir) is not None:
                    detail_text = "IQ 已回传"
                elif event_id in self.alarm_download_inflight:
                    detail_text = "IQ 回传中"
                else:
                    detail_text = "等待后台回传"
                self.alarm_records.insert(
                    0,
                    {
                        "_key": record_key,
                        "event_id": event_id,
                        "kind": "回传",
                        "time": time.strftime("%H:%M:%S"),
                        "frequency": "等待后端状态",
                        "detail": str(artifact.get("status", "")) or detail_text,
                        "alarm": True,
                    },
                )

        del self.alarm_records[30:]
        self.alarm_record_keys = {str(item.get("_key", "")) for item in self.alarm_records}
        self._render_alarm_info(alarm_count=alarm_count, pending_count=pending_count)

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
        manifest_entries = []
        for manifest_path in self.LOCAL_ALARM_ARTIFACT_DIR.glob("*/manifest.json"):
            try:
                manifest_entries.append((manifest_path.stat().st_mtime, manifest_path))
            except OSError:
                continue
        manifest_entries.sort(key=lambda item: item[0], reverse=True)

        records = []
        for downloaded_epoch, manifest_path in manifest_entries[:200]:
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if self._alarm_artifact_iq_path(manifest_path.parent, manifest) is None:
                    continue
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
                status = f"{event_type}/IQ 已回传"
                records.append((downloaded_epoch, event_id, event_time, frequency_text, probability_text, status))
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
            self.alarm_count_var.set(f"报警记录：{len(manifest_entries)} 条")

    def _alarm_artifact_iq_path(self, event_dir, manifest=None):
        if manifest is None:
            manifest_path = event_dir / "manifest.json"
            if manifest_path.is_file():
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    manifest = {}
            else:
                manifest = {}

        candidates = []
        iq_name = str(manifest.get("iq_file", "") or "").strip()
        if iq_name:
            candidates.append(event_dir / iq_name)
        source_iq = str(manifest.get("source_iq_file", "") or "").strip()
        if source_iq:
            candidates.append(event_dir / Path(source_iq).name)
        candidates.extend(sorted(event_dir.glob("*.iq")))

        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return None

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
        iq_path = self._alarm_artifact_iq_path(event_dir)
        if iq_path is not None:
            self._open_alarm_iq_viewer(iq_path)
            return
        if self._schedule_alarm_artifact(event_id, open_when_ready=True):
            messagebox.showinfo("正在准备", "这条记录的 IQ 文件还没就绪，已开始准备，完成后会自动打开。", parent=self)
            return
        self._refresh_alarm_records_table(force=True)
        messagebox.showinfo("详情未就绪", "这条记录的 IQ 文件还没准备好，已刷新报警记录。", parent=self)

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
        now = time.time()
        with self.artifact_lock:
            if event_id in self.alarm_download_inflight:
                return False
            if event_id in self.alarm_downloaded and not open_when_ready:
                return False
            if now < self.alarm_retry_after.get(event_id, 0.0):
                return False
            if local_manifest.is_file():
                try:
                    manifest = json.loads(local_manifest.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    manifest = {}
                if self._alarm_artifact_iq_path(event_dir, manifest) is not None:
                    self.alarm_downloaded.add(event_id)
                    self.after(0, lambda event_id=event_id: self._mark_alarm_record_ready(event_id))
                    self.after(0, lambda: self._refresh_alarm_records_table(force=True))
                    return False
            self.alarm_download_inflight.add(event_id)
        client = self._client()
        self.after(0, lambda event_id=event_id: self._mark_alarm_record_building(event_id))
        threading.Thread(
            target=self._prepare_alarm_detail_worker,
            args=(event_id, open_when_ready, client),
            daemon=True,
        ).start()
        return True

    def _prepare_alarm_detail_worker(self, event_id, open_when_ready=False, client=None):
        try:
            event_dir = self.LOCAL_ALARM_ARTIFACT_DIR / event_id
            manifest_path = event_dir / "manifest.json"
            if manifest_path.is_file():
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            else:
                payload = client.call(f"/api/alarm-artifacts/{event_id}", timeout=15)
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
                    client=client,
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
                    client=client,
                )
                metadata_part.replace(metadata_path)

            with self.artifact_lock:
                self.alarm_downloaded.add(event_id)
                self.alarm_retry_after.pop(event_id, None)
            self.after(0, lambda event_id=event_id: self._mark_alarm_record_ready(event_id))
            self.after(0, lambda: self._refresh_alarm_records_table(force=True))
            if open_when_ready:
                self.after(0, lambda path=iq_path: self._open_alarm_iq_viewer(path))
                self.after(0, lambda: self.status_label.configure(text="报警详情已打开。"))
            else:
                self.after(0, lambda: self.status_label.configure(text="报警 IQ 已回传，可在报警记录中打开详情。"))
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
        self._update_alarm_record_detail(event_id, "IQ 回传中")

    def _mark_alarm_record_ready(self, event_id):
        self._update_alarm_record_detail(event_id, "IQ 已回传")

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

    def _client(self):
        return OrangePiApiClient(self._selected_control_url(), self.control_token_var.get())

    @staticmethod
    def _alarm_viewer_python():
        env_python = os.environ.get("VHF_ALARM_VIEWER_PYTHON", "").strip()
        if env_python:
            candidate = Path(env_python)
            if candidate.is_file():
                return candidate

        for candidate in (Path(r"D:\anconda\python.exe"), Path(sys.executable)):
            if candidate.is_file():
                return candidate
        return Path(sys.executable)

    def _download_remote_file(self, path, destination, client=None):
        api_client = client if client is not None else self._client()
        return api_client.download(
            path,
            destination,
            timeout=30,
            chunk_size=1024 * 1024,
            throttle_sec=0.0,
        )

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

    def _open_alarm_iq_viewer(self, iq_path):
        viewer = self.ALARM_DETAIL_VIEWER
        if not viewer.is_file():
            messagebox.showerror("打开失败", f"找不到 IQ 查看器：{viewer}", parent=self)
            return
        python_exe = self._alarm_viewer_python()
        if self.spectrogram_viewer_proc is not None and self.spectrogram_viewer_proc.poll() is None:
            self.spectrogram_viewer_proc.terminate()
        try:
            self.spectrogram_viewer_proc = subprocess.Popen(
                [str(python_exe), str(viewer), str(iq_path)],
                cwd=str(viewer.parent),
            )
        except Exception as error:
            messagebox.showerror("打开失败", f"IQ 查看器启动失败：\n{error}", parent=self)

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
        visible_indexes = self._visible_band_indexes()
        axis_partition_width = (right - left) / len(self.partitions)

        canvas.create_rectangle(
            left,
            top,
            right,
            card_bottom,
            outline="#cbd5e1",
            fill="#ffffff",
            width=1,
        )

        if not visible_indexes:
            canvas.create_text(
                (left + right) / 2,
                (top + card_bottom) / 2,
                text="暂无已配置频段，请在右侧添加频段",
                fill="#64748b",
                font=("Microsoft YaHei UI", 12),
            )
            self._draw_axis(canvas, left, right, axis_y, axis_partition_width)
            return

        card_width = (right - left) / len(visible_indexes)
        for draw_index, index in enumerate(visible_indexes):
            x0 = left + draw_index * card_width
            x1 = left + (draw_index + 1) * card_width
            config = self.configs[index]
            start = float(config.get("start_freq", self.partitions[index][0]))
            end = float(config.get("end_freq", self.partitions[index][1]))
            display_status = self.band_display_states.get(index, "idle")
            meta = self.BAND_DISPLAY_META.get(display_status, self.BAND_DISPLAY_META["idle"])
            highlighted_partition = (
                self.active_partition
                if self.frequency_config_locked
                else self.selected_partition
            )
            is_highlighted = highlighted_partition == index
            outline = "#1d6fd8" if is_highlighted else "#cbd5e1"
            width_px = 2.2 if is_highlighted else 1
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
                text=self._compact_range_text(start, end),
                fill="#111827",
                font=("Microsoft YaHei UI", 11, "bold"),
                justify="center",
                tags=(tag, "partition"),
            )

            badge_w = min(80, max(48, card_width - 22))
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
                top + 186,
                text=f"{config.get('name', f'Band {index + 1}')}\n已选 {len(enabled_points)} 个频点",
                fill="#334155",
                font=("Microsoft YaHei UI", 8),
                justify="center",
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

        self._draw_axis(canvas, left, right, axis_y, axis_partition_width)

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
        if self.frequency_config_locked:
            self.band_canvas.configure(cursor="")
            return
        self.band_canvas.configure(
            cursor="hand2" if self._partition_at(event.x, event.y) is not None else ""
        )

    def _handle_band_click(self, event):
        if self.frequency_config_locked:
            self.status_label.configure(text="采集运行中，频段配置已锁定；暂停采集后才能修改。")
            return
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

        self.config_mode_var.set(
            self.CONFIG_MODE_FULL_AUTO
            if self._is_full_band_auto_config()
            else self.CONFIG_MODE_CUSTOM
        )
        self.selected_partition = 0
        self.selected_monitor_frequency = None
        self.monitor_states.clear()
        self._reset_band_display_states()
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
        indexes = self._band_indexes_for_frequency(float(key))
        if indexes:
            self.selected_partition = indexes[0]
        self.monitor_panel.grid_remove()
        self._render_point_list()
        self._redraw_band()
        self.status_label.configure(text=f"已选择 {float(key):.3f} MHz，检测结果在下方实时日志显示")
        if isinstance(self.latest_realtime_status, dict):
            self._apply_realtime_status(self.latest_realtime_status)
        self._request_realtime_status_once()

    def _build_live_monitor_placeholder(self):
        return None

    def _monitor_tick(self):
        now = time.monotonic()
        if (
            self.enable_realtime_stream_var.get()
            and now - self.last_status_received_at > 8.0
            and now - self.last_status_poll_at > 8.0
            and not self.status_request_inflight
        ):
            self.last_status_poll_at = now
            self._request_realtime_status_once()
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

    def _append_live_result_log(self, line, tag="normal"):
        text = self.live_result_text
        if text is None:
            return
        text.insert("end", line.rstrip() + "\n", tag)
        try:
            line_count = int(float(text.index("end-1c").split(".")[0]))
        except (TypeError, ValueError):
            line_count = 0
        if line_count > 500:
            text.delete("2.0", f"{line_count - 450}.0")
        text.see("end")

    @staticmethod
    def _format_result_time(value):
        if not value:
            return time.strftime("%Y-%m-%d %H:%M:%S")
        text = str(value).replace("T", " ")
        if "+" in text:
            text = text.split("+", 1)[0]
        if "." in text:
            text = text.split(".", 1)[0]
        return text

    @staticmethod
    def _format_result_state(item, latest_window):
        decision = str(item.get("decision", "") or "").upper()
        if isinstance(latest_window, dict) and latest_window.get("segment_bad") is not None:
            return "异常" if bool(latest_window.get("segment_bad")) else "正常"
        if bool(item.get("is_round_alarm")) or bool(item.get("triggered")):
            return "异常"
        if decision in {"ALARM", "PENDING_BAD", "BAD", "ABNORMAL"}:
            return "异常"
        if decision in {"NORMAL", "OK"}:
            return "正常"
        if decision == "NO_SIGNAL":
            return "无信号"
        return "未知"

    def _append_result_logs_from_frequencies(self, frequencies):
        if not isinstance(frequencies, dict):
            return
        if len(self.result_log_seen) > 3000:
            self.result_log_seen.clear()
        rows = []
        for item in frequencies.values():
            if not isinstance(item, dict):
                continue
            windows = item.get("windows", [])
            if not isinstance(windows, list) or not windows:
                continue
            latest = windows[-1] if isinstance(windows[-1], dict) else {}
            freq_mhz = item.get("frequency_mhz", "")
            try:
                freq_text = f"{float(freq_mhz):.3f} MHz"
            except (TypeError, ValueError):
                freq_text = str(freq_mhz or "--")
            band = self._band_label_for_frequency(freq_mhz, item.get("current_band") or item.get("band") or "--")
            result = self._format_result_state(item, latest)
            timestamp = self._format_result_time(latest.get("time") if isinstance(latest, dict) else "")
            row_key = (
                str(item.get("round_id", "")),
                band,
                freq_text,
                str(latest.get("iq_file", "")),
                str(latest.get("segment_index", "")),
                result,
            )
            if row_key in self.result_log_seen:
                continue
            self.result_log_seen.add(row_key)
            rows.append(f"{timestamp}：{band}：{freq_text}：{result}")
        for line in rows:
            self._append_live_result_log(line, "alarm" if line.endswith("：异常") else "normal")

    def _append_result_logs_from_status_logs(self, result_logs):
        if not isinstance(result_logs, list):
            return 0
        if len(self.result_log_seen) > 3000:
            self.result_log_seen.clear()
        appended = 0
        for item in result_logs:
            if not isinstance(item, dict):
                continue
            timestamp = self._format_result_time(item.get("time", ""))
            raw_result = str(item.get("result", "") or "").upper()
            if raw_result == "NO_SIGNAL":
                freq_value = None
                freq_text = "--"
            else:
                try:
                    freq_value = item.get("frequency_mhz")
                    freq_text = f"{float(freq_value):.3f} MHz"
                except (TypeError, ValueError):
                    freq_hz = item.get("frequency_hz", "")
                    try:
                        freq_value = float(freq_hz) / 1_000_000.0
                        freq_text = f"{freq_value:.3f} MHz"
                    except (TypeError, ValueError):
                        freq_value = None
                        freq_text = str(freq_hz or "--")
            band = self._band_label_for_frequency(freq_value, item.get("band") or "--")
            result = str(item.get("status_text") or "").strip()
            if not result:
                if raw_result in {"ALARM", "BAD", "ABNORMAL", "PENDING_BAD"}:
                    result = "异常"
                elif raw_result in {"NORMAL", "OK"}:
                    result = "正常"
                elif raw_result == "NO_SIGNAL":
                    result = "无信号"
                else:
                    result = "未知"
            row_key = (
                timestamp,
                band,
                freq_text,
                result,
                str(item.get("iq_name", "")),
                str(item.get("segment_index", "")),
            )
            if row_key in self.result_log_seen:
                continue
            self.result_log_seen.add(row_key)
            self._append_live_result_log(
                f"{timestamp}：{band}：{freq_text}：{result}",
                "alarm" if result == "异常" else "normal",
            )
            appended += 1
        return appended

    def _update_alarm_info_from_result_logs(self, result_logs):
        if not isinstance(result_logs, list):
            self._render_alarm_info()
            return
        alarm_frequencies = set()
        for item in result_logs:
            if not isinstance(item, dict):
                continue
            raw_result = str(item.get("result", "") or "").upper()
            status_text = str(item.get("status_text", "") or "")
            if "alarm_triggered" in item:
                triggered_value = item.get("alarm_triggered")
                alarm_triggered = (
                    str(triggered_value).strip().lower() in {"1", "true", "yes", "on"}
                    if isinstance(triggered_value, str)
                    else bool(triggered_value)
                )
                if not alarm_triggered:
                    continue
            elif raw_result not in {"ALARM", "BAD", "ABNORMAL", "PENDING_BAD"} and "异常" not in status_text:
                continue
            timestamp = self._format_result_time(item.get("time", ""))
            freq_mhz = item.get("frequency_mhz", "")
            try:
                band_freq_mhz = float(freq_mhz)
                frequency = f"{band_freq_mhz:.3f} MHz"
            except (TypeError, ValueError):
                freq_hz = item.get("frequency_hz", "")
                try:
                    band_freq_mhz = float(freq_hz) / 1_000_000.0
                    frequency = f"{band_freq_mhz:.3f} MHz"
                except (TypeError, ValueError):
                    band_freq_mhz = None
                    frequency = str(freq_mhz or "未知频点")
            alarm_frequencies.add(frequency)
            band = self._band_label_for_frequency(band_freq_mhz, item.get("band") or "实时结果")
            record_key = (
                f"result:{timestamp}:{frequency}:"
                f"{item.get('iq_name', '')}:{item.get('segment_index', '')}"
            )
            if record_key in self.alarm_record_keys:
                continue
            self.alarm_record_keys.add(record_key)
            self.alarm_records.insert(
                0,
                {
                    "_key": record_key,
                    "kind": "报警",
                    "time": timestamp[-8:] if len(timestamp) >= 8 else timestamp,
                    "frequency": frequency,
                    "detail": band,
                    "alarm": True,
                },
            )
        del self.alarm_records[30:]
        self.alarm_record_keys = {str(item.get("_key", "")) for item in self.alarm_records}
        self._render_alarm_info(alarm_count=len(alarm_frequencies), pending_count=0)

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
        indexes = self._band_indexes_for_frequency(float(frequency_key))
        if not indexes:
            return
        state = self._get_monitor_state(frequency_key)
        self._set_band_status(indexes, "alarm" if state["alarm"] else "monitoring")

    def _set_partition_status(self, index, status):
        if index is None or index not in self.configs:
            return
        if status == "alarm":
            display_status = "alarm"
        elif status in {"monitoring", "signal", "normal"}:
            display_status = "normal"
        elif status in {"idle", "unconfigured"}:
            display_status = "idle"
        else:
            return
        self.band_display_states[index] = display_status

    def _set_band_status(self, indexes, status):
        for index in indexes:
            self._set_partition_status(index, status)

    def _reset_band_display_states(self):
        self.band_display_states = {index: "idle" for index in self.configs}
        self.band_frequency_states.clear()
        self.band_result_seen.clear()
        self.band_results_initialized = False
        self.last_band_signature = ""

    def _band_indexes_for_result_log(self, item, frequency_mhz):
        raw_band = str(item.get("band", "") or "").replace(" ", "").lower()
        if raw_band:
            matches = []
            for index, config in self.configs.items():
                if not self._is_band_visible(index, config):
                    continue
                try:
                    start = float(config.get("start_freq", self.partitions[index][0]))
                    end = float(config.get("end_freq", self.partitions[index][1]))
                except (TypeError, ValueError):
                    continue
                label = f"{self._compact_mhz(start)}-{self._compact_mhz(end)}MHz".lower()
                if raw_band == label:
                    matches.append(index)
            if matches:
                return matches
        return self._band_indexes_for_frequency(frequency_mhz)

    def _update_band_display_from_result_logs(self, result_logs):
        if not isinstance(result_logs, list):
            return False

        rows = []
        for item in result_logs:
            if not isinstance(item, dict):
                continue
            key = (
                str(item.get("time", "")),
                str(item.get("band", "")),
                str(item.get("frequency_hz", item.get("frequency_mhz", ""))),
                str(item.get("result", item.get("status_text", ""))),
                str(item.get("iq_name", "")),
                str(item.get("segment_index", "")),
            )
            rows.append((key, item))

        if not self.band_results_initialized:
            self.band_result_seen.update(key for key, _item in rows)
            self.band_results_initialized = True
            return False

        changed = False
        for key, item in rows:
            if key in self.band_result_seen:
                continue
            self.band_result_seen.add(key)
            try:
                frequency_mhz = float(item.get("frequency_mhz"))
            except (TypeError, ValueError):
                try:
                    frequency_mhz = float(item.get("frequency_hz")) / 1_000_000.0
                except (TypeError, ValueError):
                    frequency_mhz = None

            raw_result = str(item.get("result", "") or "").upper()
            status_text = str(item.get("status_text", "") or "")
            if "is_round_alarm" in item:
                round_alarm_value = item.get("is_round_alarm")
                is_round_alarm = (
                    str(round_alarm_value).strip().lower() in {"1", "true", "yes", "on"}
                    if isinstance(round_alarm_value, str)
                    else bool(round_alarm_value)
                )
            else:
                is_round_alarm = (
                    raw_result in {"ALARM", "BAD", "ABNORMAL", "PENDING_BAD"}
                    or "异常" in status_text
                )
            display_status = "alarm" if is_round_alarm else "normal"
            frequency_key = (
                self._frequency_key(frequency_mhz)
                if frequency_mhz is not None and frequency_mhz > 0
                else "__no_signal__"
            )
            for index in self._band_indexes_for_result_log(item, frequency_mhz):
                frequency_states = self.band_frequency_states.setdefault(index, {})
                frequency_states[frequency_key] = display_status
                band_status = "alarm" if "alarm" in frequency_states.values() else "normal"
                if self.band_display_states.get(index, "idle") != band_status:
                    self.band_display_states[index] = band_status
                    changed = True
        return changed

    def _apply_existing_alarm_statuses(self):
        for frequency_key, state in self.monitor_states.items():
            if not state.get("alarm"):
                continue
            try:
                frequency = float(frequency_key)
            except (TypeError, ValueError):
                continue
            self._set_band_status(self._band_indexes_for_frequency(frequency), "alarm")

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

    @staticmethod
    def _profile_key(value):
        chars = []
        for char in str(value or "").strip().lower():
            chars.append(char if char.isalnum() else "_")
        key = "".join(chars)
        while "__" in key:
            key = key.replace("__", "_")
        key = key.strip("_")
        base, separator, suffix = key.rpartition("_w")
        if separator and suffix.isdigit():
            return base
        return key

    def _partition_for_active_capture(self, capture):
        if not isinstance(capture, dict) or not capture.get("running"):
            return None

        visible_indexes = self._visible_band_indexes()
        profile_key = self._profile_key(capture.get("profile_name", ""))
        if profile_key:
            for index in visible_indexes:
                config_name = self.configs.get(index, {}).get("name", f"Band {index + 1}")
                if self._profile_key(config_name) == profile_key:
                    return index

        try:
            lower_mhz = float(capture.get("lower_hz", 0) or 0) / 1_000_000.0
            upper_mhz = float(capture.get("upper_hz", 0) or 0) / 1_000_000.0
        except (TypeError, ValueError):
            return None
        if upper_mhz <= lower_mhz:
            return None

        candidates = []
        center_mhz = (lower_mhz + upper_mhz) / 2.0
        for index in visible_indexes:
            config = self.configs[index]
            try:
                start = float(config.get("start_freq", self.partitions[index][0]))
                end = float(config.get("end_freq", self.partitions[index][1]))
            except (TypeError, ValueError):
                continue
            overlap = max(0.0, min(end, upper_mhz) - max(start, lower_mhz))
            boundary_error = abs(start - lower_mhz) + abs(end - upper_mhz)
            contains_center = start <= center_mhz < end
            if overlap > 0 or contains_center:
                candidates.append((boundary_error, -overlap, index))

        if not candidates:
            return None
        candidates.sort()
        return candidates[0][2]

    def _partition_for_latest_result(self, result_logs):
        if not isinstance(result_logs, list):
            return None
        for item in reversed(result_logs):
            if not isinstance(item, dict):
                continue
            try:
                frequency_mhz = float(item.get("frequency_mhz"))
            except (TypeError, ValueError):
                try:
                    frequency_mhz = float(item.get("frequency_hz")) / 1_000_000.0
                except (TypeError, ValueError):
                    frequency_mhz = None
            indexes = self._band_indexes_for_result_log(item, frequency_mhz)
            if indexes:
                return indexes[0]
        return None

    def _apply_frequency_config_lock(self):
        if not hasattr(self, "config_content"):
            return

        def apply_to_children(parent):
            for child in parent.winfo_children():
                if isinstance(child, ttk.Combobox):
                    child.configure(state="disabled" if self.frequency_config_locked else "readonly")
                elif isinstance(
                    child,
                    (ttk.Button, ttk.Entry, ttk.Spinbox, ttk.Checkbutton),
                ):
                    child.configure(state="disabled" if self.frequency_config_locked else "normal")
                elif isinstance(child, tk.Entry):
                    child.configure(state="disabled" if self.frequency_config_locked else "normal")
                apply_to_children(child)

        apply_to_children(self.config_content)
        for name in ("auto_open_frequency_check", "reload_config_button", "config_mode_box"):
            widget = getattr(self, name, None)
            if widget is not None:
                unlocked_state = "readonly" if isinstance(widget, ttk.Combobox) else "normal"
                widget.configure(
                    state="disabled" if self.frequency_config_locked else unlocked_state
                )

        lock_label = getattr(self, "config_lock_label", None)
        if lock_label is not None:
            if self.frequency_config_locked:
                lock_label.grid()
            else:
                lock_label.grid_remove()
        if hasattr(self, "band_canvas") and self.frequency_config_locked:
            self.band_canvas.configure(cursor="")

    def _set_frequency_config_locked(self, locked):
        locked = bool(locked)
        if locked == self.frequency_config_locked:
            return False
        self.frequency_config_locked = locked
        self._apply_frequency_config_lock()
        if locked:
            self.status_label.configure(text="采集运行中，频段配置已锁定；蓝色边框跟随当前采集频段。")
        else:
            self.status_label.configure(text="采集已暂停或停止，可以修改频段配置。")
        return True

    def _frequency_config_action_allowed(self):
        if not self.frequency_config_locked:
            return True
        self.status_label.configure(text="采集运行中，不能修改频段配置；请先暂停采集。")
        return False

    def _load_selected_partition(self):
        self.draft_points = copy.deepcopy(self.configs[self.selected_partition]["points"])
        self._build_config_panel()
        self._render_point_list()
        self._apply_frequency_config_lock()
        current = self.configs.get(self.selected_partition, self._default_band_config(self.selected_partition))
        start = float(current.get("start_freq", self.partitions[self.selected_partition][0]))
        end = float(current.get("end_freq", self.partitions[self.selected_partition][1]))
        mode = str(current.get("mode", "manual")).strip().lower() or "manual"
        self.status_label.configure(text=f"正在配置 {start:.3f}-{end:.3f} MHz 频段（{mode}）")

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
                item.columnconfigure(0, weight=0)
                item.columnconfigure(1, weight=0, minsize=110)
                item.columnconfigure(2, weight=0)
                item.columnconfigure(3, weight=0)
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
                    text="选择",
                    width=4,
                    command=lambda value=point["value"]: self._open_monitor_frequency(value),
                ).grid(row=0, column=2, sticky="e", padx=(80, 6))

                ttk.Button(
                    item,
                    text="删除",
                    width=4,
                    command=lambda current=row: self._delete_frequency(current),
                ).grid(row=0, column=3, sticky="e", padx=(0, 8))

                if row < len(self.draft_points) - 1:
                    ttk.Separator(self.point_list, orient="horizontal").grid(
                        row=row * 2 + 1,
                        column=0,
                        sticky="ew",
                    )

        if hasattr(self, "point_list_canvas"):
            self.point_list.update_idletasks()
            self.point_list_canvas.configure(scrollregion=self.point_list_canvas.bbox("all"))
        self._update_count_label()

    def _make_enabled_trace(self, index, var):
        def update_enabled(*_args):
            if self.frequency_config_locked:
                return
            if index < len(self.draft_points):
                self.draft_points[index]["enabled"] = var.get()
                self._update_count_label()

        return update_enabled

    def _update_count_label(self):
        enabled_count = sum(1 for point in self.draft_points if point["enabled"])
        mode = str(self.band_mode_var.get()).strip().lower() if hasattr(self, "band_mode_var") else "manual"
        if mode == "auto":
            self.count_label.configure(text=f"自动检测模式：已填写 {enabled_count} 个参考频点（可留空）")
        else:
            self.count_label.configure(text=f"当前已选择 {enabled_count} 个监测频点")

    def _add_frequency(self):
        if not self._frequency_config_action_allowed():
            return
        start, end = self._current_band_range()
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

    def _points_outside_range(self, points, start, end):
        invalid = []
        for point in points:
            try:
                value = float(point.get("value", 0.0))
            except (TypeError, ValueError):
                invalid.append(point)
                continue
            if not start <= value < end:
                invalid.append(point)
        return invalid

    def _delete_frequency(self, index):
        if not self._frequency_config_action_allowed():
            return
        if index < len(self.draft_points):
            del self.draft_points[index]
            self._render_point_list()

    def _clear_points(self):
        if not self._frequency_config_action_allowed():
            return
        if not self.draft_points:
            return
        if not messagebox.askyesno("清空频点", "确认清空当前分区的所有监测频点？", parent=self):
            return
        self.draft_points = []
        self._render_point_list()

    def _add_band(self):
        if not self._frequency_config_action_allowed():
            return
        self.config_mode_var.set(self.CONFIG_MODE_CUSTOM)
        for index in sorted(self.configs):
            if self._is_band_visible(index):
                continue
            start, end = self.partitions[index]
            midpoint = round((start + end) / 2.0, 3)
            self.configs[index] = {
                "status": "configured",
                "points": [{"value": midpoint, "enabled": True}],
                "name": f"Band {index + 1}",
                "start_freq": float(start),
                "end_freq": float(end),
                "mode": "manual",
                "total_time": float(self.SAMPLE_SECONDS),
                "sample_time": float(self.WINDOW_SECONDS),
                "interval": 0.0,
            }
            self.selected_partition = index
            self.draft_points = copy.deepcopy(self.configs[index]["points"])
            self._build_config_panel()
            self._render_point_list()
            self._redraw_band()
            self.status_label.configure(text=f"已新增 {start:.3f}-{end:.3f} MHz 频段")
            return
        messagebox.showinfo("没有空位", "当前没有可新增的空频段。", parent=self)

    def _delete_band(self):
        if not self._frequency_config_action_allowed():
            return
        self.config_mode_var.set(self.CONFIG_MODE_CUSTOM)
        current = self.configs.get(self.selected_partition, {})
        if not self._is_band_visible(self.selected_partition, current):
            messagebox.showinfo("未配置", "当前选中的频段还未配置。", parent=self)
            return
        if not messagebox.askyesno("删除频段", "确认删除当前频段？删除后上方将不再显示。", parent=self):
            return
        self.configs[self.selected_partition] = self._default_band_config(self.selected_partition)
        self.draft_points = []
        visible = self._visible_band_indexes()
        self.selected_partition = visible[0] if visible else 0
        self._build_config_panel()
        self._render_point_list()
        self._redraw_band()
        self.status_label.configure(text="频段已删除。")

    def _enabled_frequencies(self):
        values = []
        for config in self.configs.values():
            if str(config.get("mode", "manual")).strip().lower() != "manual":
                continue
            for point in config["points"]:
                if point["enabled"]:
                    values.append(round(float(point["value"]), 3))
        return sorted(set(values))

    def _serialize_config(self, configs=None):
        configs = self.configs if configs is None else configs
        bands = []
        partitions = []
        target_freqs = []
        for index, (start, end) in enumerate(self.partitions):
            config = configs[index]
            points = sorted(config["points"], key=lambda point: point["value"])
            enabled_points = [point for point in points if point["enabled"] and str(config.get("mode", "manual")).strip().lower() == "manual"]
            target_freqs.extend(point["value"] for point in enabled_points)
            band = {
                "partition": index + 1,
                "name": config.get("name", f"Band {index + 1}"),
                "range": f"{float(config.get('start_freq', start)):.3f}-{float(config.get('end_freq', end)):.3f}",
                "start_freq": round(float(config.get("start_freq", start)), 3),
                "end_freq": round(float(config.get("end_freq", end)), 3),
                "mode": str(config.get("mode", "manual")),
                "monitor_points": [
                    {
                        "frequency": round(float(point["value"]), 3),
                        "enabled": bool(point["enabled"]),
                    }
                    for point in points
                ],
                "total_time": round(float(config.get("total_time", self.SAMPLE_SECONDS)), 3),
                "sample_time": round(float(config.get("sample_time", self.WINDOW_SECONDS)), 3),
                "interval": round(float(config.get("interval", 0.0)), 3),
                "status": config.get("status", "unconfigured"),
            }
            bands.append(band)
            partitions.append(
                {
                    "partition": index + 1,
                    "name": band["name"],
                    "range": band["range"],
                    "start_freq": band["start_freq"],
                    "end_freq": band["end_freq"],
                    "mode": band["mode"],
                    "status": band["status"],
                    "points": band["monitor_points"],
                    "total_time": band["total_time"],
                    "sample_time": band["sample_time"],
                }
            )
        return {
            "bands": bands,
            "partitions": partitions,
            "target_freqs": [f"{freq:.3f}M" for freq in sorted(set(target_freqs))],
        }

    def _write_config_files(self):
        data = self._serialize_config()
        self.config_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        if not self._is_full_band_auto_config():
            self.custom_config_path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

        enabled_freqs = [round(float(freq), 3) for freq in self._enabled_frequencies()]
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
            target["bands"] = data["bands"]
            target["partitions"] = data["partitions"]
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
        serialized = self._serialize_config()
        target["bands"] = serialized["bands"]
        target["partitions"] = serialized["partitions"]
        target["target_freqs"] = [f"{freq:.3f}M" for freq in enabled_freqs]
        return target

    def _sync_to_orangepi(self, enabled_freqs):
        base_url = self._selected_control_url()
        target = self._build_target_payload(enabled_freqs)
        result = self._client().call(
            "/api/config",
            method="POST",
            data={"target_config": target},
            timeout=10,
        )
        if not result.get("ok"):
            raise RuntimeError(result.get("error", "unknown error"))
        return base_url

    def _request_json(self, path, timeout=8):
        return self._client().call(path, timeout=timeout)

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
                    def handle_event(payload):
                        status = payload.get("status", {}) if isinstance(payload, dict) else {}
                        if isinstance(status, dict):
                            self.push_queue.put(("STATUS", status))

                    self._client().stream_events(
                        on_event=handle_event,
                        interval_sec=0.75,
                        lite=False,
                        monitor=False,
                        results=True,
                        timeout=15,
                        stop_check=lambda gen=generation: gen != self.event_stream_generation,
                    )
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
                payload = self._request_json("/api/status?logs=0&results=1", timeout=5)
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
            self.status_label.configure(text="正在连接香橙派实时日志推送...")
            self._start_event_stream()
        else:
            self._stop_event_stream("实时日志推送已关闭，频点配置保持轻量模式。")

    def _stop_event_stream(self, message):
        self.event_stream_generation += 1
        self.event_stream_running = False
        self.status_label.configure(text=message)

    def _drain_push_queue(self):
        latest_status = None
        latest_error = None
        while True:
            try:
                kind, payload = self.push_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "STATUS":
                latest_status = payload
            elif kind == "ERROR":
                latest_error = payload
        if latest_status is not None:
            self._apply_realtime_status(latest_status)
        if latest_error is not None:
            self.status_label.configure(text=f"实时推送断开，正在等待重连：{latest_error}")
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
        self._render_control_status(status)
        active_capture = status.get("active_capture", {})
        self.active_capture = active_capture if isinstance(active_capture, dict) else {"running": False}
        active_processing = status.get("active_processing", {})
        self.active_processing = active_processing if isinstance(active_processing, dict) else {"running": False}
        result_logs = status.get("result_logs", [])
        capture_running = bool(processes.get("capture", {}).get("running")) if isinstance(processes, dict) else False
        next_active_partition = (
            self._partition_for_active_capture(self.active_capture)
            if capture_running
            else None
        )
        if capture_running and next_active_partition is None:
            next_active_partition = self._partition_for_latest_result(result_logs)
        lock_changed = self._set_frequency_config_locked(capture_running)
        active_partition_changed = next_active_partition != self.active_partition
        self.active_partition = next_active_partition
        if lock_changed or active_partition_changed:
            self._redraw_band()
        self._maybe_schedule_alarm_artifact(status)
        if "result_logs" in status and isinstance(result_logs, list):
            if self._update_band_display_from_result_logs(result_logs):
                self._redraw_band()
            appended = self._append_result_logs_from_status_logs(result_logs)
            self._update_alarm_info_from_result_logs(result_logs)
            total = len(result_logs)
            if appended:
                self.status_label.configure(
                    text=f"实时日志已更新 {time.strftime('%H:%M:%S')}：新增 {appended} 条"
                )
            else:
                self.status_label.configure(
                    text=f"实时日志持续接收 {time.strftime('%H:%M:%S')}：最近 {total} 条"
                )
            self._write_realtime_log(
                f"状态={status.get('machine_state', '')} result_logs={total} appended={appended}"
            )
            return

        monitor = status.get("monitor", {})
        frequencies = monitor.get("frequencies", {}) if isinstance(monitor, dict) else {}
        if not isinstance(frequencies, dict):
            self._write_realtime_log("收到状态，但 monitor.frequencies 不是字典")
            return
        self._append_result_logs_from_frequencies(frequencies)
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
                text=f"实时日志已更新 {time.strftime('%H:%M:%S')}：{len(frequencies)} 个频点"
            )
        signature = json.dumps(frequencies, sort_keys=True, ensure_ascii=False)
        active_signature = json.dumps(self.active_capture, sort_keys=True, ensure_ascii=False)
        processing_signature = json.dumps(self.active_processing, sort_keys=True, ensure_ascii=False)
        selected_signature = str(self.selected_monitor_frequency or "")
        combined_signature = signature + active_signature + processing_signature + selected_signature
        if combined_signature == self.last_monitor_signature:
            return
        self.last_monitor_signature = combined_signature

        for state in self.monitor_states.values():
            state["active"] = False

        if not frequencies:
            self._redraw_band()
            return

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
                partitions = self._band_indexes_for_frequency(mhz)
                if partitions:
                    self._set_band_status(partitions, "monitoring")
                continue

            is_active_frequency = bool(item.get("active", False))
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
                state["active"] = is_active_frequency or bool(all_windows) or bool(backend_states)

                partitions = self._band_indexes_for_frequency(mhz)
                if partitions and state["active"]:
                    if state["alarm"]:
                        self._set_band_status(partitions, "alarm")
                    elif any(value == "bad" for value in state["windows"]):
                        self._set_band_status(partitions, "signal")
                    elif any(value in {"good", "bad", "current"} for value in state["windows"]):
                        self._set_band_status(partitions, "monitoring")
                continue

            raw_windows = all_windows
            window_states = ["pending"] * self._window_count()
            events = []
            for window in raw_windows[-self._window_count():]:
                is_bad = bool(window.get("segment_bad"))
                window_index = self._window_index_from_result(window)
                if window_index is None:
                    continue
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

            partitions = self._band_indexes_for_frequency(mhz)
            if partitions and state["active"]:
                if state["alarm"]:
                    self._set_band_status(partitions, "alarm")
                elif any(value == "bad" for value in state["windows"]):
                    self._set_band_status(partitions, "signal")
                elif raw_windows:
                    self._set_band_status(partitions, "monitoring")

        band_signature = json.dumps(
            {
                "statuses": dict(self.band_display_states),
                "selected_partition": self.selected_partition,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        if band_signature != self.last_band_signature:
            self.last_band_signature = band_signature
            self._redraw_band()

    def _save_selected_partition(self):
        if not self._frequency_config_action_allowed():
            return
        busy, reason = self._remote_is_busy()
        if busy:
            messagebox.showwarning("运行中不能修改频点", reason, parent=self)
            self.status_label.configure(text="监测运行中，频点配置未保存。请先停止监测。")
            return

        try:
            start_freq = round(float(self.band_start_var.get()), 3)
            end_freq = round(float(self.band_end_var.get()), 3)
            total_time = max(0.0, float(self.band_total_time_var.get()))
            sample_time = max(0.0, float(self.band_sample_time_var.get()))
        except ValueError:
            messagebox.showwarning("频段参数错误", "请检查起始频率、终止频率和时间参数是否为有效数字。", parent=self)
            return

        if end_freq <= start_freq:
            messagebox.showwarning("频段范围错误", "终止频率必须大于起始频率。", parent=self)
            return

        mode = str(self.band_mode_var.get()).strip().lower() or "manual"
        if mode not in {"manual", "auto"}:
            messagebox.showwarning("模式错误", "频段模式只能是 manual 或 auto。", parent=self)
            return

        enabled_count = sum(1 for point in self.draft_points if point["enabled"])
        if mode == "manual" and enabled_count == 0:
            messagebox.showwarning("缺少监测频点", "手动模式下请至少保留一个启用频点。", parent=self)
            return

        invalid_points = self._points_outside_range(self.draft_points, start_freq, end_freq)
        if invalid_points:
            preview = ", ".join(f"{float(point.get('value', 0.0)):.3f} MHz" for point in invalid_points[:5])
            if len(invalid_points) > 5:
                preview += " ..."
            messagebox.showwarning(
                "频点越界",
                (
                    f"当前频段范围是 {start_freq:.3f}-{end_freq:.3f} MHz，"
                    f"下面这些频点不在范围内，先删掉或调整后再保存：\n{preview}"
                ),
                parent=self,
            )
            return

        status = "configured" if (mode == "auto" or enabled_count) else "unconfigured"
        self.configs[self.selected_partition] = {
            "status": status,
            "points": copy.deepcopy(self.draft_points),
            "name": f"Band {self.selected_partition + 1}",
            "start_freq": start_freq,
            "end_freq": end_freq,
            "mode": mode,
            "total_time": total_time,
            "sample_time": sample_time,
            "interval": 0.0,
        }
        self.config_mode_var.set(
            self.CONFIG_MODE_FULL_AUTO
            if self._is_full_band_auto_config()
            else self.CONFIG_MODE_CUSTOM
        )
        self.band_display_states[self.selected_partition] = "idle"
        self.band_frequency_states.pop(self.selected_partition, None)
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
                f"已保存 {start_freq:.3f}-{end_freq:.3f} MHz：{enabled_count} 个监测频点；"
                f"总启用 {total_count} 个，已同步到香橙派 {remote_url}"
            )
        )
        self._redraw_band()


if __name__ == "__main__":
    app = VhfFrequencyApp()
    app.mainloop()

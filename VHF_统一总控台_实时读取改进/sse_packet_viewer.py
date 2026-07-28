# -*- coding: utf-8 -*-
"""Minimal SSE packet viewer for the Orange Pi VHF control service.

This is intentionally not a visualization UI. It only shows received SSE
payloads as text so packet size, timing, and raw fields can be inspected.
"""

import json
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk
from urllib import error, request

from orangepi_control_urls import control_url_choices, default_control_url, normalize_control_url


DEFAULT_BASE_URL = default_control_url()
DEFAULT_PATH = "/api/events?logs=0&results=1&interval=0.75"
MAX_TEXT_LINES = 1200


def now_text_ms():
    now = time.time()
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)) + ".%03d" % int((now % 1) * 1000)


def remote_time_text(value):
    if not isinstance(value, (int, float)):
        return "-"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(value)) + ".%03d" % int((value % 1) * 1000)


class SsePacketViewer(tk.Tk):
    def __init__(self):
        tk.Tk.__init__(self)
        self.title("SSE 回传信息包查看器")
        self.geometry("1180x760")
        self.minsize(900, 560)

        self.queue = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.packet_count = 0
        self.last_receive_time = 0.0

        self.base_url_choices = control_url_choices()
        self.base_url_var = tk.StringVar(value=DEFAULT_BASE_URL)
        self.path_var = tk.StringVar(value=DEFAULT_PATH)
        self.status_var = tk.StringVar(value="未连接")
        self.full_packet_var = tk.BooleanVar(value=False)
        self.pretty_var = tk.BooleanVar(value=True)

        self._build_layout()
        self.after(100, self._drain_queue)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_layout(self):
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        top = ttk.Frame(self, padding=(12, 10, 12, 6))
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(1, weight=1)

        ttk.Label(top, text="Base URL").grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Combobox(
            top,
            textvariable=self.base_url_var,
            values=self.base_url_choices,
            state="normal",
        ).grid(row=0, column=1, sticky="ew", padx=(0, 8))
        self.start_button = ttk.Button(top, text="开始接收", command=self.start_stream)
        self.start_button.grid(row=0, column=2, sticky="e", padx=(0, 8))
        self.stop_button = ttk.Button(top, text="停止", command=self.stop_stream, state="disabled")
        self.stop_button.grid(row=0, column=3, sticky="e", padx=(0, 8))
        ttk.Button(top, text="清空", command=self.clear_text).grid(row=0, column=4, sticky="e")

        opts = ttk.Frame(self, padding=(12, 0, 12, 6))
        opts.grid(row=1, column=0, sticky="ew")
        opts.columnconfigure(1, weight=1)
        ttk.Label(opts, text="SSE Path").grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Entry(opts, textvariable=self.path_var).grid(row=0, column=1, sticky="ew", padx=(0, 8))
        ttk.Checkbutton(opts, text="显示完整 JSON", variable=self.full_packet_var).grid(row=0, column=2, sticky="e", padx=(0, 10))
        ttk.Checkbutton(opts, text="JSON 格式化", variable=self.pretty_var).grid(row=0, column=3, sticky="e")

        box = ttk.Frame(self, padding=(12, 0, 12, 8))
        box.grid(row=2, column=0, sticky="nsew")
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)

        self.text = tk.Text(box, font=("Consolas", 10), wrap="none", undo=False)
        self.text.grid(row=0, column=0, sticky="nsew")
        yscroll = ttk.Scrollbar(box, orient="vertical", command=self.text.yview)
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll = ttk.Scrollbar(box, orient="horizontal", command=self.text.xview)
        xscroll.grid(row=1, column=0, sticky="ew")
        self.text.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)

        footer = ttk.Frame(self, padding=(12, 0, 12, 10))
        footer.grid(row=3, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.status_var).grid(row=0, column=0, sticky="w")

        self._append_text("准备就绪。点击“开始接收”后，只显示香橙派 SSE 回传的信息包。\n")

    def start_stream(self):
        if self.worker is not None and self.worker.is_alive():
            return
        self.stop_event.clear()
        self.packet_count = 0
        self.last_receive_time = 0.0
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.status_var.set("正在连接...")
        self.worker = threading.Thread(target=self._stream_worker)
        self.worker.daemon = True
        self.worker.start()

    def stop_stream(self):
        self.stop_event.set()
        self.status_var.set("正在停止...")
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")

    def clear_text(self):
        self.text.delete("1.0", "end")

    def _stream_worker(self):
        base_url = self.selected_base_url()
        path = self.path_var.get().strip()
        if not path.startswith("/"):
            path = "/" + path
        url = base_url + path
        self.queue.put(("INFO", "连接 " + url))

        try:
            req = request.Request(url, headers={"Accept": "text/event-stream"}, method="GET")
            response = request.urlopen(req, timeout=20)
            self.queue.put(("OPEN", None))
            with response:
                event_lines = []
                for raw_line in response:
                    if self.stop_event.is_set():
                        break
                    line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                    if line:
                        event_lines.append(line)
                        continue
                    data_lines = [item[6:] for item in event_lines if item.startswith("data: ")]
                    event_lines = []
                    if not data_lines:
                        continue
                    raw_data = "\n".join(data_lines)
                    received_at = time.time()
                    raw_bytes = len(raw_data.encode("utf-8", errors="replace"))
                    try:
                        payload = json.loads(raw_data)
                    except ValueError:
                        payload = raw_data
                    self.queue.put(("PACKET", received_at, raw_bytes, payload))
        except error.HTTPError as exc:
            self.queue.put(("ERROR", "HTTP %s: %s" % (exc.code, exc.reason)))
        except error.URLError as exc:
            self.queue.put(("ERROR", "URL error: %s" % exc.reason))
        except Exception as exc:
            self.queue.put(("ERROR", str(exc)))
        finally:
            self.queue.put(("CLOSED", None))

    def _drain_queue(self):
        while True:
            try:
                item = self.queue.get_nowait()
            except queue.Empty:
                break
            kind = item[0]
            if kind == "INFO":
                self._append_text("[%s] %s\n" % (now_text_ms(), item[1]))
            elif kind == "OPEN":
                self.status_var.set("已连接，等待数据包...")
                self._append_text("[%s] SSE 已连接\n" % now_text_ms())
            elif kind == "PACKET":
                self._render_packet(item[1], item[2], item[3])
            elif kind == "ERROR":
                self.status_var.set("连接错误：" + str(item[1]))
                self._append_text("[%s] ERROR %s\n" % (now_text_ms(), item[1]))
            elif kind == "CLOSED":
                self.start_button.configure(state="normal")
                self.stop_button.configure(state="disabled")
                if self.stop_event.is_set():
                    self.status_var.set("已停止")
                else:
                    self.status_var.set("连接已断开")
                self._append_text("[%s] SSE 连接结束\n" % now_text_ms())
        self.after(100, self._drain_queue)

    def _render_packet(self, received_at, raw_bytes, payload):
        self.packet_count += 1
        gap_ms = "-"
        if self.last_receive_time:
            gap_ms = str(int((received_at - self.last_receive_time) * 1000))
        self.last_receive_time = received_at

        remote = "-"
        if isinstance(payload, dict):
            remote = remote_time_text(payload.get("time"))

        if not self.full_packet_var.get():
            line = self._build_summary_line(received_at, remote, gap_ms, raw_bytes, payload)
            self._append_text(line + "\n")
            self.status_var.set("已接收 %d 包，最近 %.2f KB，gap=%s ms" % (self.packet_count, raw_bytes / 1024.0, gap_ms))
            return

        header = (
            "\n===== #%d 本地接收 %s | 远端time %s | 间隔 %s ms | payload %.2f KB =====\n"
            % (self.packet_count, now_text_ms(), remote, gap_ms, raw_bytes / 1024.0)
        )
        if self.pretty_var.get() and isinstance(payload, dict):
            body = json.dumps(payload, ensure_ascii=False, indent=2)
        else:
            body = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self._append_text(header + body + "\n")
        self.status_var.set("已接收 %d 包，最近 %.2f KB，本地 %s" % (self.packet_count, raw_bytes / 1024.0, now_text_ms()))

    def selected_base_url(self):
        text = normalize_control_url(self.base_url_var.get())
        return text or default_control_url()

    @staticmethod
    def _decision_text(item, latest_window):
        if isinstance(latest_window, dict) and latest_window.get("segment_bad") is not None:
            return "异常" if latest_window.get("segment_bad") else "正常"
        decision = str(item.get("decision", "") or "").upper()
        if item.get("is_round_alarm") or item.get("triggered"):
            return "异常"
        if decision in {"ALARM", "PENDING_BAD", "BAD", "ABNORMAL"}:
            return "异常"
        if decision in {"NORMAL", "OK"}:
            return "正常"
        if decision == "NO_SIGNAL":
            return "无信号"
        return decision or "未知"

    def _build_frequency_summary(self, status):
        result_logs = status.get("result_logs", []) if isinstance(status, dict) else []
        if isinstance(result_logs, list) and result_logs:
            parts = []
            for item in result_logs[-8:]:
                if not isinstance(item, dict):
                    continue
                try:
                    freq = "%.3f" % float(item.get("frequency_mhz", 0.0))
                except (TypeError, ValueError):
                    freq = str(item.get("frequency_mhz", "--"))
                band = str(item.get("band") or "--")
                result = str(item.get("status_text") or item.get("result") or "--")
                parts.append("%s %sMHz %s" % (band, freq, result))
            return "results=" + ("; ".join(parts) if parts else "-")

        monitor = status.get("monitor", {}) if isinstance(status, dict) else {}
        frequencies = monitor.get("frequencies", {}) if isinstance(monitor, dict) else {}
        if not isinstance(frequencies, dict) or not frequencies:
            return "freqs=-"
        parts = []
        for item in frequencies.values():
            if not isinstance(item, dict):
                continue
            try:
                freq = "%.3f" % float(item.get("frequency_mhz", 0.0))
            except (TypeError, ValueError):
                freq = str(item.get("frequency_mhz", "--"))
            windows = item.get("windows", [])
            latest = windows[-1] if isinstance(windows, list) and windows and isinstance(windows[-1], dict) else {}
            segment = latest.get("segment_index", "-") if isinstance(latest, dict) else "-"
            parts.append("%sMHz W%s %s" % (freq, segment, self._decision_text(item, latest)))
        return "freqs=" + ("; ".join(parts[:8]) if parts else "-")

    def _build_summary_line(self, received_at, remote, gap_ms, raw_bytes, payload):
        if not isinstance(payload, dict):
            return "%s | #%d | remote=%s | gap=%s ms | %.2f KB | non-json payload" % (
                now_text_ms(),
                self.packet_count,
                remote,
                gap_ms,
                raw_bytes / 1024.0,
            )

        status = payload.get("status", {})
        if not isinstance(status, dict):
            status = {}
        counts = status.get("counts", {})
        if not isinstance(counts, dict):
            counts = {}
        active_capture = status.get("active_capture", {})
        if not isinstance(active_capture, dict):
            active_capture = {}
        active_processing = status.get("active_processing", {})
        if not isinstance(active_processing, dict):
            active_processing = {}

        capture_band = active_capture.get("profile_name") or "-"
        processing_band = active_processing.get("profile_name") or "-"
        return (
            "%s | #%d | remote=%s | gap=%s ms | %.2f KB | state=%s | "
            "cap=%s pipe=%s pending=%s | capture=%s | processing=%s | %s"
            % (
                now_text_ms(),
                self.packet_count,
                remote,
                gap_ms,
                raw_bytes / 1024.0,
                status.get("machine_state", "-"),
                counts.get("capture_rows", "-"),
                counts.get("processed_iq_files", "-"),
                counts.get("pending_iq_files", "-"),
                capture_band,
                processing_band,
                self._build_frequency_summary(status),
            )
        )

    def _append_text(self, text):
        self.text.insert("end", text)
        self._trim_text()
        self.text.see("end")

    def _trim_text(self):
        try:
            line_count = int(float(self.text.index("end-1c").split(".")[0]))
        except (TypeError, ValueError):
            return
        if line_count > MAX_TEXT_LINES:
            self.text.delete("1.0", "%d.0" % (line_count - MAX_TEXT_LINES + 1))

    def _on_close(self):
        self.stop_event.set()
        self.destroy()


def main():
    app = SsePacketViewer()
    app.mainloop()


if __name__ == "__main__":
    main()

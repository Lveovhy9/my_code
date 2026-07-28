# -*- coding: utf-8 -*-
"""
Tkinter GUI for collecting normal-class YAMNet training clips from RTL-SDR IQ.
"""

from __future__ import annotations

import csv
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk


THIS_DIR = Path(__file__).resolve().parent
DEFAULT_INPUT_DIR = r"\\192.168.88.100\airband"
DEFAULT_DATASET_ROOT = THIS_DIR / "yamnet_normal_dataset"
DEFAULT_DEMOD_DIR = THIS_DIR / "normal_dataset_demod_wav"
DEFAULT_METADATA_CSV = THIS_DIR / "normal_dataset_metadata.csv"
DEFAULT_FREQ_TABLE = THIS_DIR / "normal_dataset_detected_freqs.csv"
BUILD_SCRIPT = THIS_DIR / "build_normal_yamnet_dataset.py"


def now_text() -> str:
    return time.strftime("%H:%M:%S")


def count_csv_rows(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as file:
            reader = csv.reader(file)
            rows = sum(1 for _ in reader)
        return max(rows - 1, 0)
    except OSError:
        return 0


def safe_delete_under_base(path: Path, base: Path) -> str:
    base_resolved = base.resolve()
    path_resolved = path.resolve() if path.exists() else path
    full = Path(os.path.abspath(path_resolved))
    if not str(full).lower().startswith(str(base_resolved).lower()):
        raise RuntimeError(f"拒绝删除脚本目录外的路径: {full}")
    if not full.exists():
        return f"未找到: {full}"
    if full.is_dir():
        shutil.rmtree(full)
    else:
        full.unlink()
    return f"已删除: {full}"


def is_unc_path(path_text: str) -> bool:
    return path_text.strip().startswith("\\\\")


class NormalDatasetCollector(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Normal 数据集可视化采集")
        self.geometry("1180x760")
        self.minsize(980, 680)

        self.output_queue: queue.Queue[str] = queue.Queue()
        self.process: subprocess.Popen[str] | None = None

        self.input_dir_var = tk.StringVar(value=DEFAULT_INPUT_DIR)
        self.dataset_root_var = tk.StringVar(value=str(DEFAULT_DATASET_ROOT))
        self.demod_dir_var = tk.StringVar(value=str(DEFAULT_DEMOD_DIR))
        self.metadata_csv_var = tk.StringVar(value=str(DEFAULT_METADATA_CSV))
        self.freq_table_var = tk.StringVar(value=str(DEFAULT_FREQ_TABLE))

        self.center_freq_var = tk.StringVar(value="120400000")
        self.sample_rate_var = tk.StringVar(value="2048000")
        self.max_seconds_var = tk.StringVar(value="0")
        self.clip_seconds_var = tk.StringVar(value="2.0")
        self.step_seconds_var = tk.StringVar(value="1.0")
        self.audio_rate_var = tk.StringVar(value="16000")
        self.pattern_var = tk.StringVar(value="*.iq")
        self.class_name_var = tk.StringVar(value="normal")

        self.watch_var = tk.BooleanVar(value=True)
        self.ignore_existing_var = tk.BooleanVar(value=True)
        self.delete_no_signal_var = tk.BooleanVar(value=True)
        self.include_no_signal_var = tk.BooleanVar(value=False)
        self.normalize_clips_var = tk.BooleanVar(value=False)
        self.keep_last_short_clip_var = tk.BooleanVar(value=False)
        self.count_input_files_var = tk.BooleanVar(value=False)

        self.status_var = tk.StringVar(value="未运行")
        self.stats_var = tk.StringVar(value="统计未刷新")
        self.command_var = tk.StringVar(value="")

        self._build_ui()
        self.refresh_command_preview()
        self.after(200, self.drain_output)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def _build_ui(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        top = ttk.Frame(self, padding=(12, 10))
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(1, weight=1)

        ttk.Label(top, text="输入 IQ 目录").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(top, textvariable=self.input_dir_var).grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Button(top, text="选择", command=lambda: self.choose_dir(self.input_dir_var)).grid(row=0, column=2, padx=(8, 0), pady=3)

        ttk.Label(top, text="数据集目录").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(top, textvariable=self.dataset_root_var).grid(row=1, column=1, sticky="ew", pady=3)
        ttk.Button(top, text="选择", command=lambda: self.choose_dir(self.dataset_root_var)).grid(row=1, column=2, padx=(8, 0), pady=3)

        ttk.Label(top, text="完整解调 WAV").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(top, textvariable=self.demod_dir_var).grid(row=2, column=1, sticky="ew", pady=3)
        ttk.Button(top, text="选择", command=lambda: self.choose_dir(self.demod_dir_var)).grid(row=2, column=2, padx=(8, 0), pady=3)

        notebook = ttk.Notebook(self)
        notebook.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 10))

        settings_tab = ttk.Frame(notebook, padding=10)
        log_tab = ttk.Frame(notebook, padding=10)
        notebook.add(settings_tab, text="参数")
        notebook.add(log_tab, text="运行日志")

        self._build_settings(settings_tab)
        self._build_logs(log_tab)

        bottom = ttk.Frame(self, padding=(12, 0, 12, 12))
        bottom.grid(row=2, column=0, sticky="ew")
        bottom.columnconfigure(4, weight=1)
        ttk.Button(bottom, text="启动采集", command=self.start_collect).grid(row=0, column=0, padx=(0, 8))
        ttk.Button(bottom, text="停止", command=self.stop_collect).grid(row=0, column=1, padx=(0, 8))
        ttk.Button(bottom, text="清理输出", command=self.clear_outputs).grid(row=0, column=2, padx=(0, 8))
        ttk.Button(bottom, text="打开数据集目录", command=lambda: self.open_path(Path(self.dataset_root_var.get()))).grid(row=0, column=3, padx=(0, 8))
        ttk.Label(bottom, textvariable=self.status_var, anchor="e").grid(row=0, column=4, sticky="ew")

    def _build_settings(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        parent.columnconfigure(3, weight=1)

        paths = ttk.LabelFrame(parent, text="输出文件")
        paths.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 10))
        paths.columnconfigure(1, weight=1)

        path_rows = [
            ("元数据 CSV", self.metadata_csv_var, self.choose_file_save),
            ("频点 CSV", self.freq_table_var, self.choose_file_save),
        ]
        for index, (label, var, command) in enumerate(path_rows):
            ttk.Label(paths, text=label).grid(row=index, column=0, sticky="w", padx=(8, 8), pady=5)
            ttk.Entry(paths, textvariable=var).grid(row=index, column=1, sticky="ew", pady=5)
            ttk.Button(paths, text="选择", command=lambda v=var, c=command: c(v)).grid(row=index, column=2, padx=8, pady=5)

        params = ttk.LabelFrame(parent, text="采集参数")
        params.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(0, 10))
        for column in (1, 3, 5):
            params.columnconfigure(column, weight=1)

        rows = [
            ("中心频率 Hz", self.center_freq_var, "采样率", self.sample_rate_var, "最大秒数", self.max_seconds_var),
            ("切片秒数", self.clip_seconds_var, "步长秒数", self.step_seconds_var, "音频采样率", self.audio_rate_var),
            ("文件匹配", self.pattern_var, "类别名", self.class_name_var, "", None),
        ]
        for row_index, row in enumerate(rows):
            for group in range(3):
                label = row[group * 2]
                var = row[group * 2 + 1]
                if not label or var is None:
                    continue
                ttk.Label(params, text=label).grid(row=row_index, column=group * 2, sticky="w", padx=(8, 8), pady=5)
                ttk.Entry(params, textvariable=var, width=16).grid(row=row_index, column=group * 2 + 1, sticky="ew", pady=5)

        options = ttk.LabelFrame(parent, text="运行选项")
        options.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(0, 10))
        checks = [
            ("持续监听", self.watch_var),
            ("忽略旧 IQ", self.ignore_existing_var),
            ("删除无信号 IQ", self.delete_no_signal_var),
            ("包含无信号固定通道", self.include_no_signal_var),
            ("归一化切片", self.normalize_clips_var),
            ("保留最后短切片", self.keep_last_short_clip_var),
            ("统计输入目录", self.count_input_files_var),
        ]
        for index, (text, var) in enumerate(checks):
            ttk.Checkbutton(options, text=text, variable=var, command=self.refresh_command_preview).grid(
                row=index // 3,
                column=index % 3,
                sticky="w",
                padx=8,
                pady=5,
            )

        command_box = ttk.LabelFrame(parent, text="实际命令预览")
        command_box.grid(row=3, column=0, columnspan=4, sticky="nsew")
        command_box.columnconfigure(0, weight=1)
        parent.rowconfigure(3, weight=1)
        self.command_text = tk.Text(command_box, height=8, wrap="word", font=("Consolas", 9))
        self.command_text.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        ttk.Button(command_box, text="刷新预览", command=self.refresh_command_preview).grid(row=1, column=0, sticky="e", padx=8, pady=(0, 8))

        for var in (
            self.input_dir_var,
            self.dataset_root_var,
            self.demod_dir_var,
            self.metadata_csv_var,
            self.freq_table_var,
            self.center_freq_var,
            self.sample_rate_var,
            self.max_seconds_var,
            self.clip_seconds_var,
            self.step_seconds_var,
            self.audio_rate_var,
            self.pattern_var,
            self.class_name_var,
        ):
            var.trace_add("write", lambda *_: self.refresh_command_preview())

    def _build_logs(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(1, weight=1)

        ttk.Label(parent, textvariable=self.stats_var).grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Button(parent, text="刷新统计", command=self.refresh_stats).grid(row=0, column=1, sticky="e", pady=(0, 8))
        self.log_text = tk.Text(parent, wrap="word", font=("Consolas", 9))
        self.log_text.grid(row=1, column=0, columnspan=2, sticky="nsew")
        scroll = ttk.Scrollbar(parent, orient="vertical", command=self.log_text.yview)
        scroll.grid(row=1, column=2, sticky="ns")
        self.log_text.configure(yscrollcommand=scroll.set)

    def choose_dir(self, var: tk.StringVar) -> None:
        initial_dir = str(THIS_DIR) if is_unc_path(var.get()) else (var.get() or str(THIS_DIR))
        path = filedialog.askdirectory(initialdir=initial_dir)
        if path:
            var.set(path)

    def choose_file_save(self, var: tk.StringVar) -> None:
        path = filedialog.asksaveasfilename(
            initialdir=str(Path(var.get()).parent if var.get() else THIS_DIR),
            initialfile=Path(var.get()).name if var.get() else "",
            filetypes=[("CSV", "*.csv"), ("所有文件", "*.*")],
        )
        if path:
            var.set(path)

    def build_command(self) -> list[str]:
        cmd = [
            sys.executable,
            "-u",
            str(BUILD_SCRIPT),
            "--input",
            self.input_dir_var.get(),
            "--pattern",
            self.pattern_var.get() or "*.iq",
            "--input-format",
            "cu8",
            "--skip-bytes",
            "0",
            "--center-freq",
            self.center_freq_var.get(),
            "--sample-rate",
            self.sample_rate_var.get(),
            "--max-seconds",
            self.max_seconds_var.get(),
            "--dataset-root",
            self.dataset_root_var.get(),
            "--class-name",
            self.class_name_var.get() or "normal",
            "--demod-dir",
            self.demod_dir_var.get(),
            "--metadata-csv",
            self.metadata_csv_var.get(),
            "--freq-table",
            self.freq_table_var.get(),
            "--audio-rate",
            self.audio_rate_var.get(),
            "--clip-seconds",
            self.clip_seconds_var.get(),
            "--step-seconds",
            self.step_seconds_var.get(),
        ]
        if self.watch_var.get():
            cmd.append("--watch")
        if self.ignore_existing_var.get():
            cmd.append("--ignore-existing")
        if self.delete_no_signal_var.get():
            cmd.append("--delete-no-signal-iq")
        if self.include_no_signal_var.get():
            cmd.append("--include-no-signal")
        if self.normalize_clips_var.get():
            cmd.append("--normalize-clips")
        if self.keep_last_short_clip_var.get():
            cmd.append("--keep-last-short-clip")
        return cmd

    def refresh_command_preview(self) -> None:
        if not hasattr(self, "command_text"):
            return
        cmd = self.build_command()
        preview = " ".join(f'"{part}"' if " " in part else part for part in cmd)
        self.command_text.delete("1.0", "end")
        self.command_text.insert("1.0", preview)

    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start_collect(self) -> None:
        if self.is_running():
            messagebox.showinfo("正在运行", "数据采集已经在运行。")
            return
        if not BUILD_SCRIPT.exists():
            messagebox.showerror("缺少脚本", f"找不到 {BUILD_SCRIPT}")
            return

        cmd = self.build_command()
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        self.process = subprocess.Popen(
            cmd,
            cwd=str(THIS_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=flags,
        )
        self.status_var.set("运行中")
        self.append_log(f"[{now_text()}] 已启动 normal 数据集采集。\n")
        threading.Thread(target=self._pump_output, daemon=True).start()

    def stop_collect(self) -> None:
        if not self.is_running():
            self.status_var.set("未运行")
            self.append_log(f"[{now_text()}] 当前没有运行中的采集进程。\n")
            return
        assert self.process is not None
        self.append_log(f"[{now_text()}] 正在停止采集进程...\n")
        try:
            if os.name == "nt":
                self.process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                self.process.terminate()
            self.process.wait(timeout=5)
        except Exception:
            self.process.kill()
            self.process.wait(timeout=5)
        self.status_var.set("已停止")
        self.append_log(f"[{now_text()}] 已停止采集进程。\n")

    def _pump_output(self) -> None:
        assert self.process is not None
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.output_queue.put(line)
        code = self.process.wait()
        self.output_queue.put(f"[{now_text()}] 采集进程退出，代码 {code}。\n")

    def drain_output(self) -> None:
        try:
            while True:
                self.append_log(self.output_queue.get_nowait())
        except queue.Empty:
            pass
        if self.process is not None and self.process.poll() is not None:
            self.status_var.set("未运行")
        self.after(200, self.drain_output)

    def append_log(self, text: str) -> None:
        self.log_text.insert("end", text)
        self.log_text.see("end")

    def clear_outputs(self) -> None:
        if self.is_running():
            messagebox.showwarning("正在运行", "请先停止数据采集，再清理输出。")
            return
        if not messagebox.askyesno("确认清理", "将删除 normal 数据集目录、解调 WAV 目录和两个 CSV。是否继续？"):
            return

        targets = [
            Path(self.dataset_root_var.get()),
            Path(self.demod_dir_var.get()),
            Path(self.metadata_csv_var.get()),
            Path(self.freq_table_var.get()),
        ]
        for target in targets:
            try:
                self.append_log(f"[{now_text()}] {safe_delete_under_base(target, THIS_DIR)}\n")
            except Exception as exc:
                self.append_log(f"[{now_text()}] 清理失败: {exc}\n")
                messagebox.showerror("清理失败", str(exc))
                break
        self.refresh_stats()

    def refresh_stats(self) -> None:
        class_dir = Path(self.dataset_root_var.get()) / (self.class_name_var.get() or "normal")
        clip_count = len(list(class_dir.glob("*.wav"))) if class_dir.exists() else 0
        demod_count = len(list(Path(self.demod_dir_var.get()).rglob("*.wav"))) if Path(self.demod_dir_var.get()).exists() else 0
        metadata_rows = count_csv_rows(Path(self.metadata_csv_var.get()))
        freq_rows = count_csv_rows(Path(self.freq_table_var.get()))
        iq_text = "未统计"
        input_dir_text = self.input_dir_var.get()
        if self.count_input_files_var.get():
            if is_unc_path(input_dir_text):
                iq_text = "共享目录未统计"
            else:
                input_path = Path(input_dir_text)
                try:
                    if input_path.exists() and input_path.is_dir():
                        iq_text = str(len(list(input_path.glob(self.pattern_var.get() or "*.iq"))))
                    else:
                        iq_text = "目录不存在"
                except OSError as exc:
                    iq_text = f"统计失败: {exc}"
        self.stats_var.set(
            f"输入 IQ: {iq_text} | 训练切片: {clip_count} | 完整解调 WAV: {demod_count} | 元数据: {metadata_rows} | 频点记录: {freq_rows}"
        )

    def open_path(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        os.startfile(str(path))

    def on_close(self) -> None:
        if self.is_running():
            if not messagebox.askyesno("退出", "采集仍在运行，是否停止并退出？"):
                return
            self.stop_collect()
        self.destroy()


def main() -> int:
    app = NormalDatasetCollector()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

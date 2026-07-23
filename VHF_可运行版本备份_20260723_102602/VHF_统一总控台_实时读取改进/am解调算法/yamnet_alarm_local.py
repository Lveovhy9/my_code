# -*- coding: utf-8 -*-
"""
Local YAMNet-based alarm classifier for demodulated audio files.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List

import librosa
import numpy as np


os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
os.environ["TF_CPP_MIN_LOG_LEVEL"] = "3"

import tensorflow as tf


@dataclass(frozen=True)
class AlarmConfig:
    yamnet_path: str
    model_path: str
    sample_rate: int = 16000
    window_seconds: float = 2.0
    step_seconds: float = 1.0
    frame_thresh: float = 0.60
    min_bad_windows: int = 4
    min_consecutive_bad_windows: int = 3


@dataclass(frozen=True)
class WindowPrediction:
    start_sec: float
    end_sec: float
    prob: float
    is_alarm: bool


@dataclass(frozen=True)
class AudioAlarmResult:
    audio_path: str
    is_alarm: bool
    bad_windows: int
    total_windows: int
    max_consecutive_bad_windows: int
    max_prob: float
    windows: List[WindowPrediction]


def max_consecutive_true(flags: Iterable[bool]) -> int:
    best = 0
    current = 0
    for value in flags:
        current = current + 1 if value else 0
        if current > best:
            best = current
    return best


class YAMNetAlarmDetector:
    def __init__(self, config: AlarmConfig) -> None:
        self.config = config
        self.classifier_infer = None
        self.yamnet_infer = None

    def ensure_loaded(self) -> None:
        if self.classifier_infer is not None and self.yamnet_infer is not None:
            return

        yamnet = tf.saved_model.load(self.config.yamnet_path)
        self.yamnet_infer = yamnet.signatures["serving_default"]

        classifier = tf.saved_model.load(self.config.model_path)
        self.classifier_infer = classifier.signatures["serving_default"]

        warmup_audio = tf.zeros(
            [int(self.config.sample_rate * self.config.window_seconds)],
            dtype=tf.float32,
        )
        _ = self.yamnet_infer(warmup_audio)
        _ = self.classifier_infer(
            input_1=tf.zeros((1, 6, 1024), dtype=tf.float32)
        )

    def load_audio(self, path: str) -> tuple[np.ndarray, int]:
        audio, sr = librosa.load(path, sr=None, mono=True)
        audio = audio.astype(np.float32)
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        if peak > 0.0:
            audio = audio / peak
        return audio, sr

    def preprocess(self, audio: np.ndarray, sr: int) -> np.ndarray:
        if sr != self.config.sample_rate:
            audio = librosa.resample(audio, orig_sr=sr, target_sr=self.config.sample_rate)
        return audio.astype(np.float32, copy=False)

    def predict_windows(self, audio: np.ndarray, sr: int) -> List[WindowPrediction]:
        self.ensure_loaded()

        audio = self.preprocess(audio, sr)
        sr = self.config.sample_rate
        win = int(self.config.window_seconds * sr)
        step = int(self.config.step_seconds * sr)

        if len(audio) < win:
            audio = np.pad(audio, (0, win - len(audio)))

        results: List[WindowPrediction] = []
        for start in range(0, len(audio) - win + 1, step):
            chunk = audio[start:start + win]
            feature = self.yamnet_infer(tf.constant(chunk, dtype=tf.float32))["output_1"].numpy()
            feature = np.expand_dims(feature, axis=0)
            pred = self.classifier_infer(input_1=tf.constant(feature, dtype=tf.float32))
            prob = float(pred["dense_1"].numpy()[0][0])
            results.append(
                WindowPrediction(
                    start_sec=start / sr,
                    end_sec=(start + win) / sr,
                    prob=prob,
                    is_alarm=prob >= self.config.frame_thresh,
                )
            )

        return results

    def analyze_file(self, path: str) -> AudioAlarmResult:
        audio, sr = self.load_audio(path)
        windows = self.predict_windows(audio, sr)
        flags = [item.is_alarm for item in windows]
        bad_windows = int(sum(flags))
        total_windows = len(windows)
        max_consecutive = max_consecutive_true(flags)
        effective_min_bad_windows = min(self.config.min_bad_windows, total_windows)
        has_alarm = (
            total_windows > 0
            and bad_windows >= effective_min_bad_windows
            and max_consecutive >= self.config.min_consecutive_bad_windows
        )
        max_prob = max((item.prob for item in windows), default=0.0)
        return AudioAlarmResult(
            audio_path=path,
            is_alarm=has_alarm,
            bad_windows=bad_windows,
            total_windows=total_windows,
            max_consecutive_bad_windows=max_consecutive,
            max_prob=max_prob,
            windows=windows,
        )


def show_local_popup(title: str, message: str, is_alarm: bool, timeout_sec: float = 8.0) -> None:
    def worker() -> None:
        try:
            import tkinter as tk

            root = tk.Tk()
            root.title(title)
            root.attributes("-topmost", True)
            root.resizable(False, False)

            bg = "#8b0000" if is_alarm else "#14532d"
            fg = "#ffffff"
            accent = "#ffdddd" if is_alarm else "#dcfce7"
            status = "ALARM" if is_alarm else "NORMAL"

            root.configure(bg=bg)
            frame = tk.Frame(root, bg=bg, padx=18, pady=14)
            frame.pack(fill="both", expand=True)

            tk.Label(
                frame,
                text=f"{status}  {title}",
                bg=bg,
                fg=fg,
                font=("Microsoft YaHei UI", 15, "bold"),
                anchor="w",
            ).pack(fill="x")

            tk.Label(
                frame,
                text=message,
                bg=bg,
                fg=accent,
                font=("Microsoft YaHei UI", 10),
                justify="left",
                anchor="w",
                wraplength=560,
            ).pack(fill="x", pady=(10, 12))

            tk.Button(
                frame,
                text="Close",
                command=root.destroy,
                relief="flat",
                bg="#ffffff",
                fg="#111827",
                padx=16,
                pady=4,
            ).pack(anchor="e")

            root.update_idletasks()
            width = root.winfo_width()
            height = root.winfo_height()
            screen_w = root.winfo_screenwidth()
            screen_h = root.winfo_screenheight()
            root.geometry(f"+{max(20, screen_w - width - 32)}+{max(20, screen_h - height - 72)}")

            if timeout_sec > 0:
                root.after(int(timeout_sec * 1000), root.destroy)
            root.mainloop()
        except Exception:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            level = "ALARM" if is_alarm else "INFO"
            print(f"[{stamp}] [{level}] {title}: {message}", flush=True)

    threading.Thread(target=worker, daemon=True).start()


def format_alarm_summary(iq_path: str, results: List[AudioAlarmResult]) -> str:
    lines = [f"IQ: {iq_path}"]
    for item in results:
        decision = "ALARM" if item.is_alarm else "NORMAL"
        lines.append(
            f"{Path(item.audio_path).name} | {decision} | "
            f"bad={item.bad_windows}/{item.total_windows} | "
            f"max_consecutive={item.max_consecutive_bad_windows} | "
            f"max_prob={item.max_prob:.3f}"
        )
    return "\n".join(lines)

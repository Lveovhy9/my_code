import json
import sys
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QComboBox,
    QVBoxLayout,
    QWidget,
)
from scipy import signal


class IQDataViewer(QMainWindow):
    DEFAULT_SAMPLE_RATE_HZ = 2_048_000.0

    def __init__(self):
        super().__init__()
        self.setWindowTitle("RTL IQ 时频图 / 频谱图查看器")
        self.resize(1100, 820)

        self.freqs = None
        self.times = None
        self.stft_matrix = None
        self.center_freq_hz = 0.0
        self.is_hover_mode = True
        self.current_file = None

        self.init_ui()

    def init_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        layout = QVBoxLayout(central_widget)

        control_layout = QHBoxLayout()
        layout.addLayout(control_layout)

        self.btn_detail = QPushButton("选择 RTL IQ 文件")
        self.btn_detail.setFixedHeight(40)
        self.btn_detail.clicked.connect(self.on_load_data)
        control_layout.addWidget(self.btn_detail)

        self.mode_combo = QComboBox()
        self.mode_combo.setFixedHeight(40)
        self.mode_combo.addItems(["鼠标悬停更新频谱", "鼠标点击更新频谱"])
        self.mode_combo.currentIndexChanged.connect(self.on_mode_changed)
        control_layout.addWidget(self.mode_combo)

        self.status_label = QLabel("支持 RTL-SDR cu8 IQ：*.iq + 同名 *.json 元数据")
        control_layout.addWidget(self.status_label, stretch=1)

        self.graph_layout = pg.GraphicsLayoutWidget()
        layout.addWidget(self.graph_layout)

        self.plot_spectrum = self.graph_layout.addPlot(row=0, col=0, title="当前时间切片频谱")
        self.plot_spectrum.setLabel("bottom", "频率", units="Hz")
        self.plot_spectrum.setLabel("left", "功率", units="dB")
        self.spectrum_curve = self.plot_spectrum.plot(pen=pg.mkPen("y", width=2))

        self.plot_waterfall = self.graph_layout.addPlot(row=1, col=0, title="时频瀑布图")
        self.plot_waterfall.setLabel("bottom", "频率", units="Hz")
        self.plot_waterfall.setLabel("left", "时间", units="s")
        self.plot_spectrum.setXLink(self.plot_waterfall)

        self.img_item = pg.ImageItem()
        self.plot_waterfall.addItem(self.img_item)
        self.img_item.setColorMap(pg.colormap.get("viridis"))

        self.time_line = pg.InfiniteLine(
            angle=0,
            movable=False,
            pen=pg.mkPen("r", width=2, style=QtCore.Qt.DashLine),
        )
        self.plot_waterfall.addItem(self.time_line)

        self.plot_waterfall.scene().sigMouseMoved.connect(self.mouse_moved)
        self.plot_waterfall.scene().sigMouseClicked.connect(self.mouse_clicked)

    def on_mode_changed(self, index):
        self.is_hover_mode = index == 0

    def on_load_data(self):
        start_dir = self._default_open_dir()
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "选择 RTL IQ 文件",
            str(start_dir),
            "IQ files (*.iq *.bin);;All files (*)",
        )
        if not filename:
            return
        self.load_iq_file(Path(filename))

    def load_iq_file(self, iq_path):
        self.current_file = iq_path
        self.btn_detail.setText("正在读取 IQ 并计算 STFT...")
        self.status_label.setText(str(iq_path))
        QApplication.processEvents()

        try:
            metadata = self._read_metadata(iq_path)
            iq_data, sample_rate_hz, center_freq_hz, format_name = self._load_iq_samples(iq_path, metadata)
        except Exception as error:
            self.btn_detail.setText("选择 RTL IQ 文件")
            self.status_label.setText(f"加载失败：{error}")
            return

        if iq_data.size == 0:
            self.btn_detail.setText("选择 RTL IQ 文件")
            self.status_label.setText("加载失败：IQ 文件为空")
            return

        f, t_ax, zxx = signal.stft(
            iq_data,
            fs=sample_rate_hz,
            nperseg=1024,
            noverlap=512,
            return_onesided=False,
            boundary=None,
        )
        f = np.fft.fftshift(f)
        zxx = np.fft.fftshift(zxx, axes=0)

        plot_freqs = f + center_freq_hz if center_freq_hz > 0 else f
        zxx_db = 10 * np.log10(np.abs(zxx) ** 2 + 1e-12)

        self.freqs = plot_freqs
        self.times = t_ax
        self.stft_matrix = zxx_db
        self.center_freq_hz = center_freq_hz

        self.img_item.setImage(self.stft_matrix, autoLevels=True)
        self._position_waterfall_image()
        QtCore.QTimer.singleShot(0, self._fit_initial_view)

        mid_time = t_ax[len(t_ax) // 2] if len(t_ax) else 0.0
        self.time_line.setPos(mid_time)
        self.update_spectrum_slice()

        center_text = f"{center_freq_hz / 1e6:.3f} MHz" if center_freq_hz > 0 else "未知"
        self.btn_detail.setText("重新选择 RTL IQ 文件")
        self.status_label.setText(
            f"{iq_path.name} | {format_name} | fs={sample_rate_hz / 1e6:.3f} MHz | center={center_text}"
        )

    def _position_waterfall_image(self):
        if self.freqs is None or self.times is None or len(self.freqs) < 2 or len(self.times) < 2:
            return
        x_scale = (self.freqs[-1] - self.freqs[0]) / max(1, len(self.freqs) - 1)
        y_scale = (self.times[-1] - self.times[0]) / max(1, len(self.times) - 1)
        transform = QtGui.QTransform()
        transform.scale(x_scale, y_scale)
        self.img_item.setTransform(transform)
        self.img_item.setPos(self.freqs[0], self.times[0])
        self.plot_waterfall.setXRange(self.freqs[0], self.freqs[-1], padding=0)
        self.plot_waterfall.setYRange(self.times[0], self.times[-1], padding=0)

    def _fit_initial_view(self):
        if self.freqs is None or self.times is None or len(self.freqs) < 2 or len(self.times) < 2:
            return
        freq_min = float(self.freqs[0])
        freq_max = float(self.freqs[-1])
        time_min = float(self.times[0])
        time_max = float(self.times[-1])

        self.plot_waterfall.getViewBox().setRange(
            xRange=(freq_min, freq_max),
            yRange=(time_min, time_max),
            padding=0.0,
            disableAutoRange=True,
        )
        self.plot_spectrum.getViewBox().setXRange(freq_min, freq_max, padding=0.0)

    def _default_open_dir(self):
        base_dir = Path(__file__).resolve().parent.parent
        alarm_dir = base_dir / "VHF_统一总控台_实时读取改进" / "alarm_artifacts"
        if alarm_dir.is_dir():
            return alarm_dir
        iq_dir = base_dir / "project_all" / "VHF" / "rtl_iq_capture_windows" / "iq_output"
        if iq_dir.is_dir():
            return iq_dir
        return Path(__file__).resolve().parent

    def _read_metadata(self, iq_path):
        metadata_path = iq_path.with_suffix(".json")
        if metadata_path.is_file():
            return json.loads(metadata_path.read_text(encoding="utf-8-sig"))

        manifest_path = iq_path.parent / "manifest.json"
        if manifest_path.is_file():
            return json.loads(manifest_path.read_text(encoding="utf-8-sig"))

        return {}

    def _load_iq_samples(self, iq_path, metadata):
        format_name = str(metadata.get("format", "") or "").strip().lower()
        if not format_name:
            format_name = "cu8" if iq_path.suffix.lower() == ".iq" else "cf32"

        sample_rate_hz = float(
            metadata.get("sample_rate_hz")
            or metadata.get("sample_rate")
            or metadata.get("fs")
            or self.DEFAULT_SAMPLE_RATE_HZ
        )
        center_freq_hz = float(
            metadata.get("center_freq_hz")
            or metadata.get("center_frequency_hz")
            or metadata.get("fc")
            or 0.0
        )

        if format_name in {"cu8", "u8", "rtl_u8"}:
            raw = np.fromfile(iq_path, dtype=np.uint8)
            raw = raw[: raw.size - raw.size % 2]
            i_data = raw[0::2].astype(np.float32) - 127.5
            q_data = raw[1::2].astype(np.float32) - 127.5
            iq_data = (i_data + 1j * q_data) / 127.5
        elif format_name in {"cs8", "s8", "int8"}:
            raw = np.fromfile(iq_path, dtype=np.int8)
            raw = raw[: raw.size - raw.size % 2]
            iq_data = (raw[0::2].astype(np.float32) + 1j * raw[1::2].astype(np.float32)) / 128.0
        elif format_name in {"ci16", "cs16", "sc16", "int16"}:
            raw = np.fromfile(iq_path, dtype=np.int16)
            raw = raw[: raw.size - raw.size % 2]
            iq_data = (raw[0::2].astype(np.float32) + 1j * raw[1::2].astype(np.float32)) / 32768.0
        elif format_name in {"cf32", "float32", "f32"}:
            raw = np.fromfile(iq_path, dtype=np.float32)
            raw = raw[: raw.size - raw.size % 2]
            iq_data = raw[0::2] + 1j * raw[1::2]
        else:
            raise ValueError(f"不支持的 IQ 格式：{format_name}")

        return iq_data.astype(np.complex64, copy=False), sample_rate_hz, center_freq_hz, format_name

    def _set_line_to_pos(self, pos):
        if self.stft_matrix is None:
            return
        if self.plot_waterfall.sceneBoundingRect().contains(pos):
            mouse_point = self.plot_waterfall.getViewBox().mapSceneToView(pos)
            current_time = mouse_point.y()
            self.time_line.setPos(current_time)
            self.update_spectrum_slice()

    def mouse_moved(self, evt):
        if self.stft_matrix is None or not self.is_hover_mode:
            return
        self._set_line_to_pos(evt)

    def mouse_clicked(self, evt):
        if self.stft_matrix is None or self.is_hover_mode:
            return
        if evt.button() == QtCore.Qt.LeftButton:
            self._set_line_to_pos(evt.scenePos())

    def update_spectrum_slice(self):
        if self.stft_matrix is None or self.times is None or self.freqs is None:
            return

        current_time = self.time_line.value()
        idx = np.searchsorted(self.times, current_time)
        idx = np.clip(idx, 0, len(self.times) - 1)

        power_slice = self.stft_matrix[:, idx]
        self.spectrum_curve.setData(x=self.freqs, y=power_slice)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = IQDataViewer()
    window.show()
    if len(sys.argv) > 1:
        QtCore.QTimer.singleShot(0, lambda: window.load_iq_file(Path(sys.argv[1])))
    sys.exit(app.exec_())

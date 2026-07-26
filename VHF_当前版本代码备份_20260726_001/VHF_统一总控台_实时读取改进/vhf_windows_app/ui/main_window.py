from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from vhf_windows_app.application.realtime_log import build_realtime_log_entries
from vhf_windows_app.infrastructure.api_client import ApiClient
from vhf_windows_app.infrastructure.event_stream import EventStreamThread

from orangepi_control_urls import control_url_choices, default_control_url, normalize_control_url


DEFAULT_BASE_URL = default_control_url()
BASE_URL_CHOICES = control_url_choices()


class TaskSignals(QObject):
    success = Signal(object)
    error = Signal(str)


class ApiTask(QRunnable):
    def __init__(self, func: Callable[[], Any]) -> None:
        super().__init__()
        self.func = func
        self.signals = TaskSignals()

    @Slot()
    def run(self) -> None:
        try:
            self.signals.success.emit(self.func())
        except Exception as exc:  # noqa: BLE001 - show API failures in UI
            self.signals.error.emit(str(exc))


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("VHF 实时监测上位机")
        self.resize(1180, 760)

        self.thread_pool = QThreadPool.globalInstance()
        self.event_stream: EventStreamThread | None = None
        self.seen_log_signatures: set[str] = set()
        self.max_rows = 1200

        self.base_url_edit = QComboBox()
        self.base_url_edit.setEditable(True)
        self.base_url_edit.addItems(list(BASE_URL_CHOICES))
        self.base_url_edit.setCurrentText(DEFAULT_BASE_URL)
        self.token_edit = QLineEdit()
        self.token_edit.setPlaceholderText("Token，可空")
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)

        self.connection_label = QLabel("未连接")
        self.runtime_label = QLabel("状态：未知")
        self.capture_label = QLabel("采集：未知")
        self.processing_label = QLabel("处理：未知")

        self.connect_button = QPushButton("连接/健康检查")
        self.stream_button = QPushButton("开始实时日志")
        self.start_button = QPushButton("启动监测")
        self.stop_button = QPushButton("停止监测")
        self.clear_log_button = QPushButton("清空日志")

        self.log_table = QTableWidget(0, 4)
        self.log_table.setHorizontalHeaderLabels(["时间戳", "频段", "频点", "状态"])
        self.log_table.verticalHeader().setVisible(False)
        self.log_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.log_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.log_table.setAlternatingRowColors(True)
        self.log_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)

        self._build_layout()
        self._connect_signals()
        self._apply_style()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        self._stop_event_stream()
        super().closeEvent(event)

    def _build_layout(self) -> None:
        toolbar = QToolBar("主操作")
        toolbar.setMovable(False)
        toolbar.addWidget(QLabel("香橙派："))
        toolbar.addWidget(self.base_url_edit)
        toolbar.addWidget(QLabel("  "))
        toolbar.addWidget(self.token_edit)
        toolbar.addSeparator()
        toolbar.addWidget(self.connect_button)
        toolbar.addWidget(self.stream_button)
        toolbar.addWidget(self.start_button)
        toolbar.addWidget(self.stop_button)
        toolbar.addWidget(self.clear_log_button)
        self.addToolBar(toolbar)

        status_bar = QHBoxLayout()
        status_bar.addWidget(self.connection_label)
        status_bar.addWidget(self.runtime_label)
        status_bar.addWidget(self.capture_label)
        status_bar.addWidget(self.processing_label)
        status_bar.addStretch(1)

        title = QLabel("实时日志")
        title.setObjectName("PageTitle")
        subtitle = QLabel("每条日志来自香橙派 SSE 状态推送，格式为：时间戳 / 频段 / 频点。")
        subtitle.setObjectName("SubTitle")

        root = QWidget()
        layout = QVBoxLayout(root)
        layout.addLayout(status_bar)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addWidget(self.log_table, 1)
        self.setCentralWidget(root)

    def _connect_signals(self) -> None:
        self.connect_button.clicked.connect(self.health_check)
        self.stream_button.clicked.connect(self.toggle_event_stream)
        self.start_button.clicked.connect(self.start_monitor)
        self.stop_button.clicked.connect(self.stop_monitor)
        self.clear_log_button.clicked.connect(self.clear_log)

    def _apply_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow { background: #f6f8fb; }
            QToolBar { background: #ffffff; border-bottom: 1px solid #d8dee9; spacing: 8px; }
            QLineEdit, QComboBox { padding: 6px 8px; border: 1px solid #c8d0dc; border-radius: 4px; min-width: 230px; }
            QPushButton { padding: 7px 12px; border: 1px solid #b9c2d0; border-radius: 4px; background: #ffffff; }
            QPushButton:hover { background: #eef4ff; border-color: #7aa7e8; }
            QLabel { color: #1f2937; }
            QLabel#PageTitle { font-size: 24px; font-weight: 700; margin-top: 12px; }
            QLabel#SubTitle { color: #64748b; margin-bottom: 8px; }
            QTableWidget { background: #ffffff; gridline-color: #e2e8f0; border: 1px solid #d8dee9; }
            QHeaderView::section { background: #eef2f7; padding: 8px; border: none; border-right: 1px solid #d8dee9; font-weight: 700; }
            """
        )

    def api_client(self) -> ApiClient:
        return ApiClient(self.selected_base_url(), self.token_edit.text().strip())

    def selected_base_url(self) -> str:
        return normalize_control_url(self.base_url_edit.currentText()) or default_control_url()

    def run_api_task(
        self,
        label: str,
        func: Callable[[], Any],
        on_success: Callable[[Any], None] | None = None,
    ) -> None:
        self.connection_label.setText(f"{label}中...")
        task = ApiTask(func)
        task.signals.success.connect(lambda result: self._api_success(label, result, on_success))
        task.signals.error.connect(lambda error: self._api_error(label, error))
        self.thread_pool.start(task)

    def _api_success(
        self,
        label: str,
        result: Any,
        on_success: Callable[[Any], None] | None,
    ) -> None:
        self.connection_label.setText(f"{label}成功")
        if isinstance(result, dict) and isinstance(result.get("status"), dict):
            self.apply_status(result["status"])
        if on_success is not None:
            on_success(result)

    def _api_error(self, label: str, error: str) -> None:
        self.connection_label.setText(f"{label}失败")
        QMessageBox.warning(self, f"{label}失败", error)

    def health_check(self) -> None:
        client = self.api_client()
        self.run_api_task(
            "健康检查",
            lambda: client.call("GET", "/api/health", timeout=8),
            lambda _result: self.refresh_status(),
        )

    def refresh_status(self) -> None:
        client = self.api_client()
        self.run_api_task(
            "刷新状态",
            lambda: client.call("GET", "/api/status?logs=0&monitor=1&lite=1", timeout=12),
        )

    def start_monitor(self) -> None:
        client = self.api_client()
        self.run_api_task(
            "启动监测",
            lambda: client.call("POST", "/api/start", {}, timeout=260),
            lambda _result: self.refresh_status(),
        )

    def stop_monitor(self) -> None:
        client = self.api_client()
        self.run_api_task(
            "停止监测",
            lambda: client.call("POST", "/api/stop", {}, timeout=120),
            lambda _result: self.refresh_status(),
        )

    def toggle_event_stream(self) -> None:
        if self.event_stream is not None and self.event_stream.isRunning():
            self._stop_event_stream()
            self.stream_button.setText("开始实时日志")
            self.connection_label.setText("实时日志已停止")
            return

        self.event_stream = EventStreamThread(
            self.selected_base_url(),
            self.token_edit.text().strip(),
            interval_sec=0.75,
        )
        self.event_stream.connected.connect(lambda: self.connection_label.setText("SSE 已连接"))
        self.event_stream.disconnected.connect(self._event_stream_disconnected)
        self.event_stream.status_received.connect(self.apply_status)
        self.event_stream.start()
        self.stream_button.setText("停止实时日志")
        self.connection_label.setText("正在连接 SSE...")

    def _stop_event_stream(self) -> None:
        if self.event_stream is None:
            return
        self.event_stream.stop()
        self.event_stream.wait(1500)
        self.event_stream = None

    def _event_stream_disconnected(self, reason: str) -> None:
        self.connection_label.setText(f"SSE 断开：{reason}")
        self.stream_button.setText("开始实时日志")

    def apply_status(self, status: dict[str, Any]) -> None:
        self.runtime_label.setText(f"状态：{status.get('machine_state', 'UNKNOWN')}")
        active_capture = status.get("active_capture", {})
        if isinstance(active_capture, dict) and active_capture.get("running"):
            self.capture_label.setText(f"采集：{active_capture.get('profile_name', '运行中')}")
        else:
            self.capture_label.setText("采集：停止")

        active_processing = status.get("active_processing", {})
        if isinstance(active_processing, dict) and active_processing.get("running"):
            self.processing_label.setText(f"处理：{active_processing.get('profile_name', '运行中')}")
        else:
            self.processing_label.setText("处理：停止")

        entries = build_realtime_log_entries(status, self.seen_log_signatures)
        for entry in entries:
            self.append_log_row(entry.timestamp, entry.band, entry.frequency, entry.state)

    def append_log_row(self, timestamp: str, band: str, frequency: str, state: str) -> None:
        row = self.log_table.rowCount()
        self.log_table.insertRow(row)
        values = [timestamp, band, frequency, state]
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter if column < 3 else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            if state.upper() == "ALARM":
                item.setBackground(QColor("#fee2e2"))
            elif state.upper() == "PENDING_BAD":
                item.setBackground(QColor("#ffedd5"))
            self.log_table.setItem(row, column, item)

        while self.log_table.rowCount() > self.max_rows:
            self.log_table.removeRow(0)
        self.log_table.scrollToBottom()

    def clear_log(self) -> None:
        self.log_table.setRowCount(0)
        self.seen_log_signatures.clear()


def run() -> int:
    app = QApplication([])
    window = MainWindow()
    window.show()
    return app.exec()

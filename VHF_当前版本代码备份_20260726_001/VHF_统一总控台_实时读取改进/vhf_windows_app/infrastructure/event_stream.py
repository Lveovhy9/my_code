from __future__ import annotations

import json
import time
from typing import Any
from urllib import request

from PySide6.QtCore import QThread, Signal


class EventStreamThread(QThread):
    connected = Signal()
    disconnected = Signal(str)
    status_received = Signal(dict)

    def __init__(
        self,
        base_url: str,
        token: str = "",
        interval_sec: float = 0.75,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.base_url = base_url.rstrip("/")
        self.token = token.strip()
        self.interval_sec = interval_sec
        self._stopping = False

    def stop(self) -> None:
        self._stopping = True

    def run(self) -> None:
        while not self._stopping:
            try:
                self._stream_once()
            except Exception as exc:  # noqa: BLE001 - report transport errors to UI
                if not self._stopping:
                    self.disconnected.emit(str(exc))
                    time.sleep(2.0)

    def _stream_once(self) -> None:
        headers = {"Accept": "text/event-stream"}
        if self.token:
            headers["X-Control-Token"] = self.token
        url = (
            self.base_url
            + f"/api/events?logs=0&monitor=1&lite=1&interval={self.interval_sec}"
        )
        req = request.Request(url, headers=headers, method="GET")
        with request.urlopen(req, timeout=20) as response:
            self.connected.emit()
            event_lines: list[str] = []
            for raw_line in response:
                if self._stopping:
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
                if not data_lines:
                    continue

                payload: dict[str, Any] = json.loads("\n".join(data_lines))
                status = payload.get("status")
                if isinstance(status, dict):
                    status["server_time"] = payload.get("time")
                    self.status_received.emit(status)

        if not self._stopping:
            self.disconnected.emit("event stream ended")

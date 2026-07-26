# -*- coding: utf-8 -*-
"""HTTP/SSE client for the Orange Pi VHF control service."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib import error, request

from orangepi_control_urls import default_control_url


EventCallback = Callable[[Dict[str, Any]], None]
OpenCallback = Callable[[Optional[Any]], None]
StopCheck = Callable[[], bool]

DEFAULT_BASE_URL = default_control_url()


class OrangePiApiClient:
    def __init__(self, base_url: str, token: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token

    def _headers(self, accept: str = "application/json", json_body: bool = False) -> Dict[str, str]:
        headers = {"Accept": accept}
        if json_body:
            headers["Content-Type"] = "application/json; charset=utf-8"
        if self.token:
            headers["X-Control-Token"] = self.token
        return headers

    @staticmethod
    def _format_http_error(exc: Exception) -> str:
        if isinstance(exc, error.HTTPError):
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                body = ""
            detail = body.strip() or exc.reason
            return f"HTTP {exc.code}: {detail}"
        if isinstance(exc, error.URLError):
            return f"URL error: {exc.reason}"
        return str(exc)

    def call(
        self,
        path: str,
        method: str = "GET",
        data: Optional[Dict[str, Any]] = None,
        timeout: int = 10,
    ) -> Dict[str, Any]:
        body = None
        if data is not None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        req = request.Request(
            self.base_url + path,
            data=body,
            headers=self._headers(json_body=data is not None),
            method=method,
        )
        try:
            with request.urlopen(req, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            raise RuntimeError(self._format_http_error(exc)) from exc

    def stream_events(
        self,
        on_event: EventCallback,
        on_open: Optional[OpenCallback] = None,
        stop_check: Optional[StopCheck] = None,
        *,
        interval_sec: float = 1.0,
        lite: bool = False,
        monitor: bool = False,
        results: bool = False,
        timeout: int = 60,
    ) -> None:
        lite_arg = "&lite=1" if lite else ""
        monitor_arg = "&monitor=1" if monitor else ""
        results_arg = "&results=1" if results else ""
        req = request.Request(
            self.base_url + f"/api/events?logs=0&interval={interval_sec}{lite_arg}{monitor_arg}{results_arg}",
            headers=self._headers(accept="text/event-stream"),
            method="GET",
        )
        response = None
        try:
            response = request.urlopen(req, timeout=timeout)
            if on_open is not None:
                on_open(response)
            with response:
                event_lines: List[str] = []
                for raw_line in response:
                    if stop_check is not None and stop_check():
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
                        on_event(json.loads("\n".join(data_lines)))
        except Exception as exc:
            raise RuntimeError(self._format_http_error(exc)) from exc
        finally:
            if on_open is not None:
                on_open(None)

    def download(
        self,
        path: str,
        destination: Path,
        timeout: int = 30,
        chunk_size: int = 64 * 1024,
        throttle_sec: float = 0.002,
    ) -> int:
        req = request.Request(
            self.base_url + path,
            headers=self._headers(accept="application/octet-stream"),
            method="GET",
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            with request.urlopen(req, timeout=timeout) as response, destination.open("wb") as stream:
                total = 0
                while True:
                    chunk = response.read(chunk_size)
                    if not chunk:
                        break
                    stream.write(chunk)
                    total += len(chunk)
                    if throttle_sec > 0:
                        time.sleep(throttle_sec)
                return total
        except Exception as exc:
            raise RuntimeError(self._format_http_error(exc)) from exc

from __future__ import annotations

import json
from typing import Any
from urllib import request


class ApiClient:
    def __init__(self, base_url: str, token: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token.strip()

    def call(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        timeout: int = 30,
    ) -> dict[str, Any]:
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if self.token:
            headers["X-Control-Token"] = self.token

        req = request.Request(
            self.base_url + path,
            data=data,
            headers=headers,
            method=method.upper(),
        )
        with request.urlopen(req, timeout=timeout) as response:
            text = response.read().decode("utf-8")
        return json.loads(text)

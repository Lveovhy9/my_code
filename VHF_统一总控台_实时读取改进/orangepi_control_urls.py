# -*- coding: utf-8 -*-
"""Shared control-service URL helpers."""

from __future__ import annotations

import os
import re
from typing import Iterable, Tuple


DEFAULT_CONTROL_URLS: Tuple[str, str] = (
    "http://192.168.50.2:8787",
    "http://192.168.177.170:8787",
)


def normalize_control_url(value: str | None) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    return text.rstrip("/")


def _split_control_urls(text: str) -> list[str]:
    parts = re.split(r"[,\s;|]+", text.strip())
    return [normalize_control_url(item) for item in parts if normalize_control_url(item)]


def control_url_choices() -> tuple[str, ...]:
    raw = os.environ.get("VHF_CONTROL_URLS", "")
    if raw.strip():
        candidates = _split_control_urls(raw)
    else:
        candidates = list(DEFAULT_CONTROL_URLS)

    explicit = normalize_control_url(os.environ.get("VHF_CONTROL_URL", ""))
    if explicit:
        candidates = [explicit, *[item for item in candidates if item != explicit]]

    seen = set()
    unique = []
    for item in candidates:
        if item and item not in seen:
            seen.add(item)
            unique.append(item)
    return tuple(unique)


def default_control_url() -> str:
    explicit = normalize_control_url(os.environ.get("VHF_CONTROL_URL", ""))
    if explicit:
        return explicit
    choices = control_url_choices()
    return choices[0] if choices else DEFAULT_CONTROL_URLS[0]

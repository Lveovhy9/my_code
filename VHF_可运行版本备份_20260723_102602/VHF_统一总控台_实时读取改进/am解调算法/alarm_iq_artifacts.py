# -*- coding: utf-8 -*-
"""Create small, self-contained IQ evidence artifacts for alarm events."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any


def _safe_name(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value))
    return value.strip("._") or "event"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _link_or_copy(source: Path, target: Path) -> None:
    try:
        target.unlink()
    except FileNotFoundError:
        pass
    try:
        target.hardlink_to(source)
    except (AttributeError, OSError):
        shutil.copy2(source, target)


def create_iq_artifact(
    iq_path: Path,
    artifact_root: str | Path,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Archive one completed IQ and its sidecar without changing the source file."""
    source = Path(iq_path)
    if not source.is_file():
        return {"ready": False, "error": f"IQ file not found: {source}"}

    created = datetime.now().astimezone()
    event_id = f"{created.strftime('%Y%m%d_%H%M%S_%f')}_{_safe_name(source.stem)}"
    directory = Path(artifact_root) / event_id
    directory.mkdir(parents=True, exist_ok=False)

    target_iq = directory / source.name
    _link_or_copy(source, target_iq)

    source_meta = source.with_suffix(".json")
    target_meta = directory / source_meta.name
    if source_meta.is_file():
        shutil.copy2(source_meta, target_meta)

    artifact = {
        "schema_version": 1,
        "ready": True,
        "event_id": event_id,
        "created_at": created.isoformat(timespec="seconds"),
        "source_iq_file": str(source),
        "iq_file": target_iq.name,
        "iq_size_bytes": target_iq.stat().st_size,
        "iq_sha256": _sha256(target_iq),
        "metadata_file": target_meta.name if target_meta.exists() else "",
        "file_count": 1 + int(target_meta.exists()),
        "directory": str(directory),
    }
    if context:
        # Detach the context from the caller's payload. The caller attaches this
        # artifact back to that payload before upload, so retaining the same dict
        # would create a circular reference during JSON serialization.
        artifact["context"] = dict(context)

    manifest = directory / "manifest.json"
    temporary = directory / ".manifest.json.tmp"
    temporary.write_text(json.dumps(artifact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(manifest)
    artifact["manifest_file"] = manifest.name
    return artifact

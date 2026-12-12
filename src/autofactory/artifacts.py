"""Artifact files: atomic write, then independent re-read + hash + schema check before a stage may succeed."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from .config import Settings


def write_json(settings: Settings, project_id: str, kind: str, attempt: int, model: BaseModel) -> tuple[Path, str, int]:
    """Write `<kind>.a<attempt>.json` atomically. Per-attempt names stop a stale attempt clobbering the winner."""
    d = settings.artifacts_dir / project_id
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{kind}.a{attempt}.{uuid.uuid4().hex[:6]}.json"
    payload = model.model_dump_json(indent=2).encode("utf-8")
    tmp = path.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return path, hashlib.sha256(payload).hexdigest(), len(payload)


def verify(path: Path, sha256: str, model_cls: type[BaseModel]) -> list[str]:
    """Independently re-read the file. Returns a list of problems (empty = verified)."""
    if not path.is_file():
        return [f"artifact file missing: {path.name}"]
    data = path.read_bytes()
    problems = []
    if hashlib.sha256(data).hexdigest() != sha256:
        problems.append("artifact hash mismatch after write")
    try:
        model_cls.model_validate_json(data)
    except ValidationError as e:
        problems.append(f"artifact failed schema validation: {str(e)[:300]}")
    return problems


def read_json(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))

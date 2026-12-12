"""Secret redaction for anything that is stored, logged or shown."""

from __future__ import annotations

import re
from typing import Any

_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"EAA[A-Za-z0-9]{40,}"),  # Meta/Facebook access tokens
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{16,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
    re.compile(r"(?i)\b(api[_\-]?key|secret|token|password|passwd)\b(\s*[:=]\s*)(?!\[REDACTED)\S{6,}"),
]
MASK = "[REDACTED]"


def redact_text(text: str) -> tuple[str, int]:
    """Return (clean_text, number_of_replacements)."""
    count = 0
    for pat in _PATTERNS:
        if pat.groups >= 2:
            text, n = pat.subn(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)
        else:
            text, n = pat.subn(MASK, text)
        count += n
    return text, count


def redact(value: Any) -> Any:
    """Recursively redact strings inside dicts/lists."""
    if isinstance(value, str):
        return redact_text(value)[0]
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value

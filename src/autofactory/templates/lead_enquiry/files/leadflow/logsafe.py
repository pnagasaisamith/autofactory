"""Structured logging that never contains the enquiry text or raw contact details."""

from __future__ import annotations

import json
import logging

log = logging.getLogger("leadflow")


def mask_contact(contact: str) -> str:
    if "@" in contact:
        local, _, domain = contact.partition("@")
        return f"{local[:1]}***@{domain}"
    digits = [c for c in contact if c.isdigit()]
    return "***" + "".join(digits[-3:])


def log_event(event: str, **fields) -> None:
    """Fields must already be safe (ids, categories, counts, masked values)."""
    log.info(json.dumps({"event": event, **fields}, sort_keys=True))

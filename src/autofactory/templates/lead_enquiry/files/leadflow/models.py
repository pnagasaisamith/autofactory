"""Enquiry payload validation."""

from __future__ import annotations

import re
from dataclasses import dataclass

CHANNELS = ("web", "email", "whatsapp", "phone")
ALLOWED_FIELDS = {"message_id", "channel", "name", "contact", "message", "received_at"}
MAX_MESSAGE = 2000
MAX_NAME = 100

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
_PHONE = re.compile(r"^\+?[0-9][0-9 \-()]{5,18}[0-9]$")
_ID = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class ValidationError(ValueError):
    """Raised with a list of {"field": ..., "error": ...} items. Never includes the submitted values."""

    def __init__(self, errors: list[dict]):
        super().__init__("invalid enquiry")
        self.errors = errors


@dataclass(frozen=True)
class Enquiry:
    channel: str
    name: str
    contact: str
    message: str
    message_id: str | None = None
    received_at: str | None = None


def _text(payload: dict, field: str, errors: list[dict], max_len: int, required: bool = True) -> str | None:
    value = payload.get(field)
    if value is None:
        if required:
            errors.append({"field": field, "error": "is required"})
        return None
    if not isinstance(value, str):
        errors.append({"field": field, "error": "must be a string"})
        return None
    value = value.strip()
    if _CONTROL.search(value):
        errors.append({"field": field, "error": "contains control characters"})
        return None
    if required and not value:
        errors.append({"field": field, "error": "must not be empty"})
        return None
    if len(value) > max_len:
        errors.append({"field": field, "error": f"must be at most {max_len} characters"})
        return None
    return value


def validate_payload(payload: object) -> Enquiry:
    if not isinstance(payload, dict):
        raise ValidationError([{"field": "$", "error": "payload must be a JSON object"}])
    errors: list[dict] = []
    for extra in sorted(set(payload) - ALLOWED_FIELDS):
        errors.append({"field": str(extra)[:40], "error": "unknown field"})
    name = _text(payload, "name", errors, MAX_NAME)
    contact = _text(payload, "contact", errors, 254)
    message = _text(payload, "message", errors, MAX_MESSAGE)
    if contact is not None and not (_EMAIL.match(contact) or _PHONE.match(contact)):
        errors.append({"field": "contact", "error": "must be an email address or a phone number"})
    channel = payload.get("channel", "web")
    if channel not in CHANNELS:
        errors.append({"field": "channel", "error": "must be one of: " + ", ".join(CHANNELS)})
    message_id = _text(payload, "message_id", errors, 64, required=False)
    if message_id is not None and not _ID.match(message_id):
        errors.append({"field": "message_id", "error": "may contain only letters, digits, '_' and '-'"})
    received_at = _text(payload, "received_at", errors, 40, required=False)
    if errors:
        raise ValidationError(errors)
    return Enquiry(channel=channel, name=name, contact=contact, message=message, message_id=message_id, received_at=received_at)

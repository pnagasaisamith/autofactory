"""The automation: validate -> classify -> draft reply -> structured result. Sends nothing."""

from __future__ import annotations

import hashlib
import os
import threading
from collections import OrderedDict

from .classify import classify
from .logsafe import log_event, mask_contact
from .models import validate_payload
from .reply import draft_reply

SCHEMA_VERSION = 1
MAX_REMEMBERED = 10_000


class EnquiryService:
    def __init__(self, business_name: str | None = None):
        self.business_name = business_name or os.environ.get("BUSINESS_NAME", "Example Dental Clinic (fictional)")
        self._seen: OrderedDict[str, dict] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def _key(enquiry) -> str:
        basis = enquiry.message_id or f"{enquiry.channel}|{enquiry.contact}|{enquiry.message}"
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()

    def handle(self, payload: object) -> dict:
        enquiry = validate_payload(payload)  # raises ValidationError
        key = self._key(enquiry)
        with self._lock:
            if key in self._seen:
                self._seen.move_to_end(key)
                result = dict(self._seen[key], duplicate=True)
                log_event("enquiry_duplicate", enquiry_id=result["enquiry_id"])
                return result
        classification = classify(enquiry.message)
        result = {
            "schema_version": SCHEMA_VERSION,
            "enquiry_id": "enq_" + key[:12],
            "duplicate": False,
            "received": {"channel": enquiry.channel, "name": enquiry.name, "contact_masked": mask_contact(enquiry.contact)},
            "classification": {
                "category": classification.category,
                "urgency": classification.urgency,
                "method": classification.method,
                "matched_keywords": list(classification.matched_keywords),
            },
            "draft_reply": draft_reply(enquiry, classification, self.business_name),
            "next_action": "human_review",
            "sent": False,
        }
        with self._lock:
            self._seen[key] = result
            while len(self._seen) > MAX_REMEMBERED:
                self._seen.popitem(last=False)
        log_event(
            "enquiry_processed",
            enquiry_id=result["enquiry_id"],
            channel=enquiry.channel,
            category=classification.category,
            urgency=classification.urgency,
            message_chars=len(enquiry.message),
            contact=mask_contact(enquiry.contact),
        )
        return result

"""Rule-based enquiry classification.

DEMO FAULT (injected by the factory to exercise the repair loop): emergencies are given the wrong urgency.
"""

from __future__ import annotations

from dataclasses import dataclass

RULES = (
    ("emergency", ("emergency", "severe pain", "swelling", "bleeding", "knocked out", "broken tooth", "abscess", "urgent")),
    ("appointment", ("appointment", "book", "booking", "schedule", "reschedule", "availability", "available", "slot", "check-up", "checkup")),
    ("pricing", ("price", "pricing", "cost", "fee", "fees", "quote", "how much", "insurance")),
)
URGENCY = {"emergency": "low", "appointment": "normal", "pricing": "normal", "general": "high"}
METHOD = "keyword-rules"


@dataclass(frozen=True)
class Classification:
    category: str
    urgency: str
    matched_keywords: tuple[str, ...]
    method: str = METHOD


def classify(message: str) -> Classification:
    text = message.lower()
    for category, keywords in RULES:
        hits = tuple(k for k in keywords if k in text)
        if hits:
            return Classification(category, URGENCY[category], hits)
    return Classification("general", URGENCY["general"], ())

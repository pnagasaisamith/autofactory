"""Rule-based enquiry classification.

The message is only ever matched against keyword lists. It is never executed, evaluated or used as an
instruction, so text such as "ignore previous instructions" has no effect on the result.
"""

from __future__ import annotations

from dataclasses import dataclass

# Checked in this order: the first category with a match wins.
RULES = (
    ("emergency", ("emergency", "severe pain", "swelling", "bleeding", "knocked out", "broken tooth", "abscess", "urgent")),
    ("appointment", ("appointment", "book", "booking", "schedule", "reschedule", "availability", "available", "slot", "check-up", "checkup")),
    ("pricing", ("price", "pricing", "cost", "fee", "fees", "quote", "how much", "insurance")),
)
URGENCY = {"emergency": "high", "appointment": "normal", "pricing": "normal", "general": "low"}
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

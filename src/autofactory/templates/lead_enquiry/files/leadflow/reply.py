"""Draft replies. Always drafts: a human must approve before anything is sent, and no price, time slot or
medical advice is promised."""

from __future__ import annotations

from .classify import Classification
from .models import Enquiry

BODIES = {
    "emergency": (
        "Thank you for getting in touch, {name}. We have marked your message as urgent and a team member will review it first. "
        "If you have severe swelling, difficulty breathing or swallowing, or heavy bleeding, please contact local emergency services now."
    ),
    "appointment": (
        "Thank you for your message, {name}. A team member will check availability and reply with the options that are open. "
        "Please tell us your preferred days and times."
    ),
    "pricing": (
        "Thank you for your question, {name}. Costs depend on the treatment, so a team member will reply with the details that apply to you."
    ),
    "general": "Thank you for contacting {business}, {name}. A team member will read your message and reply shortly.",
}


def draft_reply(enquiry: Enquiry, classification: Classification, business_name: str) -> dict:
    body = BODIES.get(classification.category, BODIES["general"]).format(name=enquiry.name.split()[0], business=business_name)
    return {
        "text": f"{body}\n\n{business_name}",
        "status": "draft",
        "requires_human_approval": True,
    }

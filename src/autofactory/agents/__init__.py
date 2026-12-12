"""Agents: plain functions from a typed context to a validated pydantic model. They never touch the database."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ..config import Settings
from ..models import IdeaIn


class BlockedError(Exception):
    """The stage cannot proceed until something external is provided (credential, budget, approval)."""


class ApprovalRequired(BlockedError):
    """An irreversible or outward-facing action needs the owner's approval before it may run."""

    def __init__(self, action: str, summary: str):
        super().__init__(f"approval required: {action}")
        self.action, self.summary = action, summary


class PermanentError(Exception):
    """Retrying cannot help; send straight to the dead-letter state."""


@dataclass
class Usage:
    provider: str
    model: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    usd: float = 0.0
    estimated: bool = True

    @property
    def paid(self) -> bool:
        return self.provider != "heuristic"


@dataclass
class AgentContext:
    project_id: str
    idea: IdeaIn
    settings: Settings
    prior: dict[str, dict[str, Any]] = field(default_factory=dict)  # earlier stage outputs by kind
    answer: str | None = None  # owner's answer to the single clarifying question
    llm: Any = None  # LLM provider object when settings.llm_provider != "heuristic"
    workspace: Path | None = None  # per-project working directory for generated files
    approvals: dict[str, str] = field(default_factory=dict)  # action -> APPROVED | REJECTED | PENDING
    project_title: str = ""


@dataclass
class HandlerResult:
    output: BaseModel
    usage: Usage


def idea_text(idea: IdeaIn, answer: str | None = None) -> str:
    parts = [
        idea.idea,
        idea.problem,
        idea.solution,
        idea.target_customer,
        idea.preferred_technology,
        idea.deployment_environment,
        idea.business_objective,
        " ".join(idea.expected_features),
        answer or "",
    ]
    return " ".join(p for p in parts if p).lower()

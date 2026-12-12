import pytest

from autofactory.config import Settings
from autofactory.db import Database
from autofactory.models import IdeaIn
from autofactory.pipeline import Coordinator
from autofactory.worker import Worker

IDEA = IdeaIn(
    idea="WhatsApp lead-enquiry automation for a small dental clinic",
    problem="The clinic loses enquiries that arrive after hours",
    solution="Validate each enquiry, classify it, and draft a reply for review",
    target_customer="Small dental clinic owner",
    expected_features=["Classify enquiry type", "Draft reply"],
)


@pytest.fixture
def phase1_only(monkeypatch):
    """Stop the pipeline after the product brief so Phase 1 queue tests stay fast (no sandbox runs)."""
    from autofactory.pipeline import STAGE_BY_NAME

    monkeypatch.setattr(STAGE_BY_NAME["research_prd"], "next", None)


@pytest.fixture
def settings(tmp_path):
    return Settings.from_env(home=tmp_path / "data", lease_seconds=2.0, backoff_base=0.0, backoff_cap=0.0, poll_interval=0.05)


@pytest.fixture
def env(settings):
    db = Database(settings.db_path)
    coord = Coordinator(db, settings)
    worker = Worker(db, settings, coord)
    return settings, db, coord, worker


def drain(worker, limit=20):
    n = 0
    while n < limit and worker.run_once():
        n += 1
    return n

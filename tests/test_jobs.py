"""Queue semantics: leases, recovery, retry/backoff, dead-letter, idempotency, fencing, controls."""

import time

import pytest

from autofactory import jobs
from autofactory.agents import BlockedError, PermanentError
from autofactory.pipeline import STAGE_BY_NAME
from conftest import IDEA, drain

pytestmark = pytest.mark.usefixtures("phase1_only")


def job_row(db, pid, stage):
    return dict(db.conn().execute("SELECT * FROM jobs WHERE project_id=? AND stage=?", (pid, stage)).fetchone())


def test_enqueue_is_idempotent(env):
    settings, db, coord, worker = env
    pid = coord.submit_idea(IDEA)["id"]
    with db.tx() as c:
        a = jobs.enqueue(c, pid, "requirements", 3, 60)
        b = jobs.enqueue(c, pid, "requirements", 3, 60)
    assert a == b
    assert db.conn().execute("SELECT COUNT(*) n FROM jobs WHERE project_id=?", (pid,)).fetchone()["n"] == 1


def test_claim_is_exclusive(env):
    settings, db, coord, worker = env
    coord.submit_idea(IDEA)
    with db.tx() as c:
        first = jobs.claim(c, "w1", 5, 4)
    with db.tx() as c:
        second = jobs.claim(c, "w2", 5, 4)
    assert first and first["attempt"] == 1 and second is None


def test_priority_orders_claims(env):
    settings, db, coord, worker = env
    low = coord.submit_idea(IDEA.model_copy(update={"priority": 5}))["id"]
    high = coord.submit_idea(IDEA.model_copy(update={"priority": 1}))["id"]
    with db.tx() as c:
        first = jobs.claim(c, "w1", 5, 4)
    assert first["project_id"] == high and first["project_id"] != low


def test_crashed_worker_job_is_recovered_after_lease_expiry(env):
    settings, db, coord, worker = env
    pid = coord.submit_idea(IDEA)["id"]
    with db.tx() as c:  # a worker claims the job, then the process "dies": no heartbeat, no completion
        dead = jobs.claim(c, "ghost-worker", 0.2, 4)
    assert dead
    assert coord.recover() == []  # lease still valid
    time.sleep(0.4)
    reaped = coord.recover()
    assert [j["id"] for j in reaped] == [dead["id"]] and reaped[0]["new_status"] == "QUEUED"
    assert drain(worker) == 2  # recovered job runs, pipeline continues
    assert coord.get_project(pid)["status"] == "AWAITING_NEXT_STAGE"
    assert job_row(db, pid, "requirements")["attempt"] == 2


def test_stale_attempt_cannot_overwrite_newer_state(env):
    """Fencing: a worker that lost its lease must not complete the job."""
    settings, db, coord, worker = env
    pid = coord.submit_idea(IDEA)["id"]
    with db.tx() as c:
        stale = jobs.claim(c, "slow-worker", 0.1, 4)
    time.sleep(0.25)
    coord.recover()  # requeued
    ctx = coord.build_context(stale)
    result = coord.handler_for("requirements")(ctx)
    assert coord.complete_job(stale, result) is False  # discarded
    assert db.conn().execute("SELECT COUNT(*) n FROM artifacts WHERE kind='requirements'").fetchone()["n"] == 0
    assert job_row(db, pid, "requirements")["status"] == "QUEUED"


def test_retry_with_backoff_then_success(env, monkeypatch):
    settings, db, coord, worker = env
    pid = coord.submit_idea(IDEA)["id"]
    real = STAGE_BY_NAME["requirements"].handlers["heuristic"]
    calls = {"n": 0}

    def flaky(ctx):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("temporary API failure")
        return real(ctx)

    monkeypatch.setitem(STAGE_BY_NAME["requirements"].handlers, "heuristic", flaky)
    drain(worker)
    j = job_row(db, pid, "requirements")
    assert j["status"] == "SUCCEEDED" and j["attempt"] == 3 and calls["n"] == 3
    assert coord.get_project(pid)["status"] == "AWAITING_NEXT_STAGE"


def test_backoff_delays_retry(env, monkeypatch):
    settings, db, coord, worker = env
    object.__setattr__(settings, "backoff_base", 30.0)
    object.__setattr__(settings, "backoff_cap", 60.0)
    pid = coord.submit_idea(IDEA)["id"]
    monkeypatch.setitem(STAGE_BY_NAME["requirements"].handlers, "heuristic", lambda ctx: (_ for _ in ()).throw(RuntimeError("x")))
    worker.run_once()
    j = job_row(db, pid, "requirements")
    assert j["status"] == "QUEUED" and j["run_after"] > time.time() + 20
    assert worker.run_once() is False  # not runnable yet
    assert next(s for s in coord.get_project(pid)["stages"] if s["name"] == "requirements")["display_status"] == "RETRY_WAIT"


def test_dead_letter_after_max_attempts_and_manual_retry(env, monkeypatch):
    settings, db, coord, worker = env
    pid = coord.submit_idea(IDEA)["id"]
    real = STAGE_BY_NAME["requirements"].handlers["heuristic"]
    monkeypatch.setitem(STAGE_BY_NAME["requirements"].handlers, "heuristic", lambda ctx: (_ for _ in ()).throw(RuntimeError("down")))
    drain(worker)
    j = job_row(db, pid, "requirements")
    assert j["status"] == "DEAD" and j["attempt"] == 3 and "down" in j["last_error"]
    assert coord.get_project(pid)["status"] == "FAILED"
    monkeypatch.setitem(STAGE_BY_NAME["requirements"].handlers, "heuristic", real)
    assert coord.retry_job(j["id"]) is True
    drain(worker)
    assert coord.get_project(pid)["status"] == "AWAITING_NEXT_STAGE"


def test_permanent_error_skips_retries(env, monkeypatch):
    settings, db, coord, worker = env
    pid = coord.submit_idea(IDEA)["id"]
    monkeypatch.setitem(STAGE_BY_NAME["requirements"].handlers, "heuristic", lambda ctx: (_ for _ in ()).throw(PermanentError("bad input")))
    worker.run_once()
    j = job_row(db, pid, "requirements")
    assert j["status"] == "DEAD" and j["attempt"] == 1


def test_missing_credential_marks_job_blocked_not_failed(env, monkeypatch):
    settings, db, coord, worker = env
    pid = coord.submit_idea(IDEA)["id"]
    monkeypatch.setitem(STAGE_BY_NAME["requirements"].handlers, "heuristic", lambda ctx: (_ for _ in ()).throw(BlockedError("needs WHATSAPP_ACCESS_TOKEN")))
    worker.run_once()
    j = job_row(db, pid, "requirements")
    assert j["status"] == "BLOCKED" and "WHATSAPP_ACCESS_TOKEN" in j["blocked_reason"]
    assert coord.get_project(pid)["status"] == "BLOCKED"


def test_timeout_fails_the_attempt_and_discards_late_result(env, monkeypatch):
    settings, db, coord, worker = env
    pid = coord.submit_idea(IDEA)["id"]
    real = STAGE_BY_NAME["requirements"].handlers["heuristic"]

    def slow(ctx):
        time.sleep(1.0)
        return real(ctx)

    monkeypatch.setitem(STAGE_BY_NAME["requirements"].handlers, "heuristic", slow)
    with db.tx() as c:
        c.execute("UPDATE jobs SET timeout_s=0.3 WHERE project_id=?", (pid,))
    worker.run_once()
    j = job_row(db, pid, "requirements")
    assert j["status"] == "QUEUED" and "timeout" in j["last_error"]
    time.sleep(1.2)  # the late thread finishes; its result must have no effect
    assert db.conn().execute("SELECT COUNT(*) n FROM artifacts WHERE kind='requirements'").fetchone()["n"] == 0


def test_project_pause_cancel_and_global_controls(env):
    settings, db, coord, worker = env
    a = coord.submit_idea(IDEA)["id"]
    coord.set_project_paused(a, True)
    assert worker.run_once() is False  # paused project is skipped
    coord.set_project_paused(a, False)
    coord.set_global("global_paused", True)
    assert worker.run_once() is False
    coord.set_global("global_paused", False)
    coord.set_global("emergency_stop", True)
    assert worker.run_once() is False
    coord.set_global("emergency_stop", False)
    coord.cancel_project(a)
    assert coord.get_project(a)["status"] == "CANCELLED" and worker.run_once() is False


def test_emergency_stop_releases_running_job_without_burning_attempt(env):
    settings, db, coord, worker = env
    pid = coord.submit_idea(IDEA)["id"]
    with db.tx() as c:
        job = jobs.claim(c, "w1", 5, 4)
    coord.set_global("emergency_stop", True)
    assert coord.heartbeat(job) == "stop"
    j = job_row(db, pid, "requirements")
    assert j["status"] == "QUEUED" and j["attempt"] == 0


def test_cost_gate_blocks_paid_provider_without_budget(env):
    settings, db, coord, worker = env
    paid = type(settings).from_env(home=settings.home, llm_provider="anthropic", anthropic_api_key="x" * 8, anthropic_model="m")
    from autofactory.pipeline import Coordinator
    from autofactory.worker import Worker

    c2 = Coordinator(db, paid)
    w2 = Worker(db, paid, c2)
    pid = c2.submit_idea(IDEA)["id"]
    w2.run_once()  # provider refuses: prices unknown -> fail closed
    j = job_row(db, pid, "requirements")
    assert j["status"] == "BLOCKED" and "PRICE" in j["blocked_reason"]

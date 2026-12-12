"""Phase 7: simulated failures must not corrupt state or cause duplicate releases, posts or artifacts."""

import sqlite3
import threading
import time
from pathlib import Path

import pytest

from autofactory import analytics, ops
from autofactory.adapters.git import find_git
from autofactory.agents import docs, testing
from autofactory.db import Database
from autofactory.leads import LeadService
from autofactory.models import IdeaIn
from autofactory.pipeline import STAGE_BY_NAME, Coordinator
from autofactory.worker import Worker
from helpers import DENTAL, fake_run_checks, make_env, stage


@pytest.fixture
def phase1_only(monkeypatch):
    monkeypatch.setattr(STAGE_BY_NAME["research_prd"], "next", None)


def idea(i):
    return IdeaIn(idea=f"Appointment reminder bot number {i} for a tutoring business", problem="Students forget lessons", solution="Send reminders", target_customer="Tutors")


def start_workers(db, s, coord, n=4):
    ws = [Worker(db, s, coord, name=f"w{i}") for i in range(n)]
    for w in ws:
        w.start(1)
    return ws


def stop(ws):
    for w in ws:
        w.stop()


def wait_all(coord, pids, timeout=90, done=("AWAITING_NEXT_STAGE",)):
    end = time.time() + timeout
    while time.time() < end:
        if all(coord.get_project(p)["status"] in done for p in pids):
            return True
        time.sleep(0.2)
    return False


def diagnose(db):
    rows = db.conn().execute("SELECT stage,status,attempt,last_error FROM jobs WHERE status!='SUCCEEDED' LIMIT 8").fetchall()
    return str(dict(db.conn().execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())) + str([tuple(r) for r in rows])


def assert_consistent(db, pids):
    assert ops.integrity(db.path) == []
    c = db.conn()
    for pid in pids:
        jobs = c.execute("SELECT stage, status, attempt, max_attempts FROM jobs WHERE project_id=?", (pid,)).fetchall()
        assert sorted(j["stage"] for j in jobs) == ["requirements", "research_prd"]  # exactly one job per stage
        assert all(j["status"] == "SUCCEEDED" and 1 <= j["attempt"] <= j["max_attempts"] for j in jobs)
        kinds = [r["kind"] for r in c.execute("SELECT kind FROM artifacts WHERE project_id=?", (pid,))]
        assert sorted(kinds) == ["intake", "requirements", "research_prd"]  # one artifact row per kind, no duplicates


def test_many_projects_run_concurrently_exactly_once(tmp_path, phase1_only):
    s, db, coord, _ = make_env(tmp_path, max_running_jobs=8, poll_interval=0.02)
    calls = {}
    lock = threading.Lock()
    for name in ("requirements", "research_prd"):
        real = STAGE_BY_NAME[name].handlers["heuristic"]

        def counted(ctx, real=real, name=name):
            with lock:
                calls[(ctx.project_id, name)] = calls.get((ctx.project_id, name), 0) + 1
            return real(ctx)

        STAGE_BY_NAME[name].handlers["heuristic"] = counted
    try:
        pids = [coord.submit_idea(idea(i))["id"] for i in range(24)]
        ws = start_workers(db, s, coord, 4)
        assert wait_all(coord, pids)
        stop(ws)
    finally:
        STAGE_BY_NAME["requirements"].handlers["heuristic"] = STAGE_BY_NAME["requirements"].handlers["heuristic"].__defaults__[0]
        STAGE_BY_NAME["research_prd"].handlers["heuristic"] = STAGE_BY_NAME["research_prd"].handlers["heuristic"].__defaults__[0]
    assert all(v == 1 for v in calls.values()) and len(calls) == 48  # every stage handler ran exactly once
    assert_consistent(db, pids)


def test_workers_that_crash_mid_job_are_recovered_without_duplicates(tmp_path, phase1_only, monkeypatch):
    s, db, coord, _ = make_env(tmp_path, lease_seconds=5, max_running_jobs=8, poll_interval=0.05)
    seen, lock = {}, threading.Lock()
    real_execute = Worker._execute

    def flaky_execute(self, job):
        with lock:
            seen[job["id"]] = seen.get(job["id"], 0) + 1
            crash = seen[job["id"]] == 1 and int(job["id"][-1], 16) % 3 == 0  # a third of the jobs lose their worker once
        if crash:
            return  # simulated kill: no completion, no failure report, no heartbeat; the lease just expires
        return real_execute(self, job)

    monkeypatch.setattr(Worker, "_execute", flaky_execute)
    pids = [coord.submit_idea(idea(i))["id"] for i in range(18)]
    ws = start_workers(db, s, coord, 4)
    ok = wait_all(coord, pids, timeout=120)
    stop(ws)
    assert ok, diagnose(db)
    crashed = db.conn().execute("SELECT COUNT(*) n FROM events WHERE source='recovery'").fetchone()["n"]
    assert crashed >= 5  # the failure injection really happened, and recovery handled each one
    assert_consistent(db, pids)
    assert db.conn().execute("SELECT COUNT(*) n FROM jobs WHERE attempt>1").fetchone()["n"] == crashed


def test_emergency_stop_under_load_loses_no_work_and_burns_no_attempts(tmp_path, phase1_only):
    s, db, coord, _ = make_env(tmp_path, max_running_jobs=8, poll_interval=0.02, demo_stage_delay=0.4, lease_seconds=3)
    pids = [coord.submit_idea(idea(i))["id"] for i in range(8)]
    ws = start_workers(db, s, coord, 4)
    time.sleep(0.5)
    coord.set_global("emergency_stop", True)
    time.sleep(1.5)
    running = db.conn().execute("SELECT COUNT(*) n FROM jobs WHERE status='RUNNING'").fetchone()["n"]
    assert running == 0  # active work was stopped and released
    snapshot = dict(db.conn().execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status").fetchall())
    time.sleep(1.0)
    assert dict(db.conn().execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status").fetchall()) == snapshot  # nothing new started
    coord.set_global("emergency_stop", False)
    assert wait_all(coord, pids, timeout=90)
    stop(ws)
    assert db.conn().execute("SELECT MAX(attempt) m FROM jobs").fetchone()["m"] == 1  # the stop did not consume retry budget
    assert_consistent(db, pids)


@pytest.mark.skipif(find_git() is None, reason="no working git")
def test_a_crash_between_pushing_and_recording_does_not_duplicate_the_release(tmp_path, monkeypatch):
    monkeypatch.setattr(testing, "run_checks", fake_run_checks)
    monkeypatch.setattr(docs, "run_checks", fake_run_checks)
    remote = tmp_path / "remote"
    s, db, coord, w = make_env(tmp_path, release_remote_dir=str(remote), auto_approve_first_public_release=True, license_confirmed=True, owner_contact="o@example.invalid")
    real_complete = Coordinator.complete_job
    state = {"crashed": False}

    def crash_once(self, job, result):
        if job["stage"] == "github_release" and not state["crashed"]:
            state["crashed"] = True
            raise RuntimeError("simulated crash after the push, before the database was updated")
        return real_complete(self, job, result)

    monkeypatch.setattr(Coordinator, "complete_job", crash_once)
    pid = coord.submit_idea(IdeaIn(**{**DENTAL.model_dump(mode="json"), "publishing_preference": "public_open_source"}))["id"]
    for _ in range(40):
        if not w.run_once():
            break
    assert state["crashed"]
    p = coord.get_project(pid)
    assert stage(p, "github_release")["display_status"] == "SUCCEEDED"
    j = stage(p, "github_release")["job"]
    assert j["attempt"] == 2
    bare = next(remote.glob("*.git"))
    log = __import__("subprocess").run([find_git(), "--git-dir", str(bare), "log", "--oneline", "main"], capture_output=True, text=True).stdout.strip().splitlines()
    assert len(log) == 1  # one commit on the remote: the retry recognised it and did not push again
    assert db.conn().execute("SELECT COUNT(*) n FROM publications WHERE kind='repo'").fetchone()["n"] == 1


def test_online_backup_during_activity_restores_to_a_healthy_database(tmp_path, phase1_only):
    s, db, coord, _ = make_env(tmp_path, max_running_jobs=8, poll_interval=0.02)
    pids = [coord.submit_idea(idea(i))["id"] for i in range(12)]
    ws = start_workers(db, s, coord, 3)
    time.sleep(0.15)
    b = ops.backup(db, s)  # taken while workers are writing
    assert wait_all(coord, pids)
    stop(ws)
    assert ops.integrity(b) == []
    target = tmp_path / "restored" / "factory.db"
    target.parent.mkdir()
    ops.restore(b, target)
    restored = Database(target)
    n = restored.conn().execute("SELECT COUNT(*) n FROM projects").fetchone()["n"]
    assert 1 <= n <= 12 and ops.integrity(target) == []
    restored.conn().close()  # restoring over a live database is not supported: the server must be stopped first
    with pytest.raises(FileExistsError):
        ops.restore(b, target)  # never silently overwrites
    ops.restore(b, target, force=True)
    assert target.with_suffix(".before-restore").exists()
    assert not (s.home / "backups" / "admin_token").exists() and b"admin_token" not in b.read_bytes()


def test_a_corrupt_backup_is_rejected_and_corruption_is_flagged_by_health(tmp_path):
    s, db, coord, w = make_env(tmp_path)
    coord.submit_idea(idea(1))
    good = ops.backup(db, s)
    bad = tmp_path / "bad.db"
    bad.write_bytes(good.read_bytes()[:2000] + b"\x00" * 3000)
    assert ops.integrity(bad)
    with pytest.raises(ValueError):
        ops.restore(bad, tmp_path / "x.db")
    garbage = tmp_path / "g"
    garbage.mkdir()
    (garbage / "factory.db").write_bytes(b"this is not a database" * 100)
    s2 = type(s).from_env(home=garbage)
    assert ops.health(db, s2)["ok"] is False and "database integrity problem" in ops.health(db, s2)["flags"]


def test_backups_are_pruned_to_the_keep_limit(tmp_path):
    s, db, coord, w = make_env(tmp_path)
    for i in range(5):
        ops.backup(db, s, keep=3, now=1_800_000_000 + i * 10)
    assert len(list((s.home / "backups").glob("factory-*.db"))) == 3


def test_health_reports_lost_workers_and_dead_letters(tmp_path):
    s, db, coord, w = make_env(tmp_path, lease_seconds=0.2)
    pid = coord.submit_idea(idea(1))["id"]
    from autofactory import jobs

    with db.tx() as c:
        jobs.claim(c, "ghost", 0.1, 4)
    time.sleep(0.3)
    h = ops.health(db, s, worker_threads=0)
    assert h["expired_leases"] == 1 and any("expired lease" in f for f in h["flags"]) and any("no worker threads" in f for f in h["flags"])
    assert h["backup_note"] == "no backup has been taken yet" and h["ok"] is True
    assert pid


def test_analytics_mark_missing_data_unavailable_not_zero(tmp_path):
    s, db, coord, w = make_env(tmp_path)
    r = analytics.report(db, LeadService(db, s))
    t = r["technical"]
    assert t["build_success_rate"] is None and t["test_pass_rate"] is None and t["idea_to_working_seconds_median"] is None
    assert t["cost_per_completed_project_usd"] is None and t["mean_time_to_recover_seconds"] is None
    assert r["content"]["reels_published"] is None and r["content"]["observed_metrics"] is None
    assert r["business"]["conversion_won_over_qualified"] is None
    assert r["suggestions"][0]["kind"] == "insufficient_data" and r["suggestions"][0]["status"] == "PROPOSAL_ONLY"


def test_analytics_from_real_runs_and_template_review_proposal(tmp_path, monkeypatch):
    monkeypatch.setattr(testing, "run_checks", fake_run_checks)
    monkeypatch.setattr(docs, "run_checks", fake_run_checks)
    s, db, coord, w = make_env(tmp_path)
    for i in range(2):
        coord.submit_idea(IdeaIn(**{**DENTAL.model_dump(mode="json"), "title": f"Dental {i}", "idea": f"WhatsApp lead-enquiry automation number {i} for a dental clinic"}))
    for _ in range(80):
        if not w.run_once():
            break
    t = analytics.technical(db)
    assert t["completed_projects"] == 2 and t["build_success_rate"] == 1.0 and t["test_pass_rate"] == 1.0
    assert t["repair_attempts_per_build"] == 0.0 and t["idea_to_working_seconds_median"] > 0
    assert t["cost_per_completed_project_usd"] == 0.0 and "free offline" in t["cost_note"]
    assert t["failure_rate_by_stage"]["build_test"]["dead"] == 0
    # repeated repairs of the same file become a proposal (never an automatic change)
    import json

    for a in db.conn().execute("SELECT path FROM artifacts WHERE kind='build_test'").fetchall():
        d = json.loads(Path(a["path"]).read_text())
        d["repair_rounds"] = [{"round": 1, "failure_summary": "x", "action": "restored", "files_changed": ["leadflow/classify.py"]}]
        Path(a["path"]).write_text(json.dumps(d))
    sug = [x for x in analytics.suggestions(db) if x["kind"] == "template_review"]
    assert sug and "2 of 2 builds" in sug[0]["evidence"] and sug[0]["status"] == "PROPOSAL_ONLY"


def test_api_health_backup_and_analytics(tmp_path):
    from fastapi.testclient import TestClient

    from autofactory.api import create_app

    s, db, coord, w = make_env(tmp_path)
    with TestClient(create_app(s, start_workers=False), base_url="http://127.0.0.1:8765") as c:
        assert c.get("/api/health/detail").status_code == 401
        c.headers["X-Factory-Token"] = s.admin_token()
        assert c.get("/api/health/detail").json()["ok"] is True
        assert c.post("/api/backup").json()["bytes"] > 0
        assert c.get("/api/analytics").json()["technical"]["build_success_rate"] is None
    assert sqlite3.connect(next((s.home / "backups").glob("factory-*.db"))).execute("PRAGMA integrity_check").fetchone()[0] == "ok"

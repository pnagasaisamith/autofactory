"""Durable job queue on SQLite: leases, retries with backoff, idempotency, dead-letter, cancellation.

Every function takes a connection (callers wrap writes in Database.tx()).
Job states: QUEUED, RUNNING, SUCCEEDED, DEAD, CANCELLED, BLOCKED.
"""

from __future__ import annotations

import sqlite3
import time
import uuid
from typing import Any

from . import store

QUEUED, RUNNING, SUCCEEDED, DEAD, CANCELLED, BLOCKED = (
    "QUEUED",
    "RUNNING",
    "SUCCEEDED",
    "DEAD",
    "CANCELLED",
    "BLOCKED",
)


def enqueue(
    c: sqlite3.Connection, project_id: str, stage: str, max_attempts: int, timeout_s: float, now: float | None = None
) -> str:
    """Idempotent: the same project+stage always maps to one job."""
    now = now or time.time()
    key = f"{project_id}:{stage}"
    job_id = "job_" + uuid.uuid4().hex[:12]
    c.execute(
        "INSERT OR IGNORE INTO jobs(id,project_id,stage,status,max_attempts,timeout_s,run_after,idempotency_key,"
        "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (job_id, project_id, stage, QUEUED, max_attempts, timeout_s, now, key, now, now),
    )
    return c.execute("SELECT id FROM jobs WHERE idempotency_key=?", (key,)).fetchone()["id"]


def get(c: sqlite3.Connection, job_id: str) -> dict[str, Any] | None:
    return store.row(c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def claim(
    c: sqlite3.Connection, worker_id: str, lease_s: float, max_running: int, now: float | None = None
) -> dict[str, Any] | None:
    """Atomically pick the next runnable job. Returns None when nothing may run now."""
    now = now or time.time()
    if store.get_setting(c, "emergency_stop") == "1" or store.get_setting(c, "global_paused") == "1":
        return None
    running = c.execute("SELECT COUNT(*) n FROM jobs WHERE status=? AND lease_expires>?", (RUNNING, now)).fetchone()["n"]
    if running >= max_running:
        return None
    r = c.execute(
        "SELECT j.id FROM jobs j JOIN projects p ON p.id=j.project_id "
        "WHERE j.status=? AND j.run_after<=? AND p.paused=0 AND p.cancelled=0 "
        "ORDER BY p.priority ASC, j.created_at ASC LIMIT 1",
        (QUEUED, now),
    ).fetchone()
    if r is None:
        return None
    c.execute(
        "UPDATE jobs SET status=?, attempt=attempt+1, worker_id=?, lease_expires=?, "
        "started_at=COALESCE(started_at,?), updated_at=? WHERE id=?",
        (RUNNING, worker_id, now + lease_s, now, now, r["id"]),
    )
    return get(c, r["id"])


def owns(c: sqlite3.Connection, job: dict[str, Any]) -> bool:
    """Fencing check: is this exact attempt, by this worker, still the live one?"""
    r = c.execute("SELECT status, attempt, worker_id FROM jobs WHERE id=?", (job["id"],)).fetchone()
    return bool(r and r["status"] == RUNNING and r["attempt"] == job["attempt"] and r["worker_id"] == job["worker_id"])


def heartbeat(c: sqlite3.Connection, job: dict[str, Any], lease_s: float, now: float | None = None) -> bool:
    now = now or time.time()
    if not owns(c, job):
        return False
    c.execute("UPDATE jobs SET lease_expires=?, updated_at=? WHERE id=?", (now + lease_s, now, job["id"]))
    return True


def mark_success(c: sqlite3.Connection, job: dict[str, Any], now: float | None = None) -> None:
    now = now or time.time()
    c.execute(
        "UPDATE jobs SET status=?, finished_at=?, lease_expires=NULL, last_error=NULL, updated_at=? WHERE id=?",
        (SUCCEEDED, now, now, job["id"]),
    )


def backoff(attempt: int, base: float, cap: float) -> float:
    return min(cap, base * (2 ** max(0, attempt - 1)))


def fail_attempt(
    c: sqlite3.Connection,
    job: dict[str, Any],
    error: str,
    base: float,
    cap: float,
    retryable: bool = True,
    now: float | None = None,
) -> str:
    """Record a failed attempt. Returns the new status (QUEUED for retry, or DEAD)."""
    now = now or time.time()
    error = error[:2000]
    if retryable and job["attempt"] < job["max_attempts"]:
        c.execute(
            "UPDATE jobs SET status=?, run_after=?, lease_expires=NULL, last_error=?, updated_at=? WHERE id=?",
            (QUEUED, now + backoff(job["attempt"], base, cap), error, now, job["id"]),
        )
        return QUEUED
    c.execute(
        "UPDATE jobs SET status=?, lease_expires=NULL, last_error=?, finished_at=?, updated_at=? WHERE id=?",
        (DEAD, error, now, now, job["id"]),
    )
    return DEAD


def release(c: sqlite3.Connection, job: dict[str, Any], now: float | None = None) -> None:
    """Hand a running job back without burning an attempt (emergency stop)."""
    now = now or time.time()
    c.execute(
        "UPDATE jobs SET status=?, attempt=MAX(attempt-1,0), lease_expires=NULL, worker_id=NULL, run_after=?, "
        "updated_at=? WHERE id=?",
        (QUEUED, now, now, job["id"]),
    )


def block(c: sqlite3.Connection, job: dict[str, Any], reason: str, now: float | None = None) -> None:
    now = now or time.time()
    c.execute(
        "UPDATE jobs SET status=?, blocked_reason=?, lease_expires=NULL, updated_at=? WHERE id=?",
        (BLOCKED, reason[:500], now, job["id"]),
    )


def unblock(c: sqlite3.Connection, job_id: str, now: float | None = None) -> None:
    now = now or time.time()
    c.execute(
        "UPDATE jobs SET status=?, blocked_reason=NULL, run_after=?, updated_at=? WHERE id=? AND status=?",
        (QUEUED, now, now, job_id, BLOCKED),
    )


def cancel(c: sqlite3.Connection, job_id: str, now: float | None = None) -> bool:
    now = now or time.time()
    cur = c.execute(
        "UPDATE jobs SET status=?, lease_expires=NULL, finished_at=?, updated_at=? WHERE id=? AND status IN (?,?,?)",
        (CANCELLED, now, now, job_id, QUEUED, RUNNING, BLOCKED),
    )
    return cur.rowcount == 1


def retry(c: sqlite3.Connection, job_id: str, now: float | None = None) -> bool:
    """Manual retry of a dead-lettered or cancelled job: fresh attempt budget."""
    now = now or time.time()
    cur = c.execute(
        "UPDATE jobs SET status=?, attempt=0, run_after=?, last_error=NULL, finished_at=NULL, worker_id=NULL, "
        "updated_at=? WHERE id=? AND status IN (?,?)",
        (QUEUED, now, now, job_id, DEAD, CANCELLED),
    )
    return cur.rowcount == 1


def reap_expired(c: sqlite3.Connection, base: float, cap: float, now: float | None = None) -> list[dict[str, Any]]:
    """Recover jobs whose worker vanished (crash, kill, restart). This is the restart-recovery path."""
    now = now or time.time()
    out = []
    for j in store.rows(c.execute("SELECT * FROM jobs WHERE status=? AND lease_expires<?", (RUNNING, now))):
        new_status = fail_attempt(c, j, "worker lost: lease expired (process crashed or restarted)", base, cap, now=now)
        j["new_status"] = new_status
        out.append(j)
    return out


def counts(c: sqlite3.Connection) -> dict[str, int]:
    return {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status")}

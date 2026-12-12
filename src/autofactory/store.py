"""Persistence helpers. All functions take an open connection so callers can compose them in one transaction."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from typing import Any

from .redact import redact

log = logging.getLogger("autofactory")


def row(r: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(r) if r is not None else None


def rows(rs) -> list[dict[str, Any]]:
    return [dict(r) for r in rs]


# ---- events (audit + log trail) ----


def log_event(
    c: sqlite3.Connection,
    level: str,
    source: str,
    message: str,
    project_id: str | None = None,
    job_id: str | None = None,
    data: dict | None = None,
) -> None:
    """Write to the DB trail and the redacted JSONL log. Never pass secrets; redaction is a safety net."""
    message = redact(message)
    clean = redact(data) if data else None
    c.execute(
        "INSERT INTO events(ts, project_id, job_id, level, source, message, data_json) VALUES(?,?,?,?,?,?,?)",
        (time.time(), project_id, job_id, level, source, message, json.dumps(clean) if clean else None),
    )
    log.log(
        getattr(logging, level.upper(), logging.INFO),
        message,
        extra={"project_id": project_id, "job_id": job_id, "source": source, "data": clean},
    )


def list_events(c: sqlite3.Connection, project_id: str | None, after_id: int = 0, limit: int = 200):
    if project_id:
        q = "SELECT * FROM events WHERE project_id=? AND id>? ORDER BY id DESC LIMIT ?"
        args: tuple = (project_id, after_id, limit)
    else:
        q = "SELECT * FROM events WHERE id>? ORDER BY id DESC LIMIT ?"
        args = (after_id, limit)
    out = rows(c.execute(q, args))
    for e in out:
        e["data"] = json.loads(e.pop("data_json")) if e.get("data_json") else None
    return list(reversed(out))


# ---- settings ----


def get_setting(c: sqlite3.Connection, key: str, default: str = "0") -> str:
    r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_setting(c: sqlite3.Connection, key: str, value: str) -> None:
    c.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


# ---- cost ----


def record_cost(
    c: sqlite3.Connection,
    project_id: str | None,
    job_id: str | None,
    provider: str,
    model: str | None,
    tokens_in: int,
    tokens_out: int,
    usd: float,
    estimated: bool,
) -> None:
    c.execute(
        "INSERT INTO cost_records(ts,project_id,job_id,provider,model,tokens_in,tokens_out,usd,estimated)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (time.time(), project_id, job_id, provider, model, tokens_in, tokens_out, usd, int(estimated)),
    )


def spend_since(c: sqlite3.Connection, since_ts: float, project_id: str | None = None) -> float:
    if project_id:
        r = c.execute(
            "SELECT COALESCE(SUM(usd),0) s FROM cost_records WHERE ts>=? AND project_id=?", (since_ts, project_id)
        ).fetchone()
    else:
        r = c.execute("SELECT COALESCE(SUM(usd),0) s FROM cost_records WHERE ts>=?", (since_ts,)).fetchone()
    return float(r["s"])

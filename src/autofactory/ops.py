"""Operations: health, integrity checks, backup and restore (Module N/O, Phase 7)."""

from __future__ import annotations

import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from .config import Settings
from .db import MIGRATIONS, Database

CORE_TABLES = ("projects", "jobs", "artifacts", "events", "approvals", "publications", "content_items", "leads", "money")


def integrity(path: str | Path) -> list[str]:
    """Problems found in a database file (empty list = healthy)."""
    problems = []
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            res = [r[0] for r in c.execute("PRAGMA integrity_check")]
            if res != ["ok"]:
                problems.append("integrity_check: " + "; ".join(res[:3]))
            if c.execute("PRAGMA user_version").fetchone()[0] != len(MIGRATIONS):
                problems.append("schema version does not match this release")
            fk = c.execute("PRAGMA foreign_key_check").fetchall()
            if fk:
                problems.append(f"{len(fk)} foreign key violation(s)")
            for t in CORE_TABLES:
                c.execute(f"SELECT 1 FROM {t} LIMIT 1")
        finally:
            c.close()
    except sqlite3.DatabaseError as e:
        problems.append(f"cannot read database: {e}")
    return problems


def health(db: Database, settings: Settings, worker_threads: int | None = None) -> dict[str, Any]:
    c = db.conn()
    now = time.time()
    counts = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status")}
    oldest = c.execute("SELECT MIN(run_after) t FROM jobs WHERE status='QUEUED' AND run_after<=?", (now,)).fetchone()["t"]
    expired = c.execute("SELECT COUNT(*) n FROM jobs WHERE status='RUNNING' AND lease_expires<?", (now,)).fetchone()["n"]
    free = shutil.disk_usage(settings.home).free
    problems = integrity(settings.db_path)
    flags = []
    if problems:
        flags.append("database integrity problem")
    if expired:
        flags.append(f"{expired} running job(s) with an expired lease (worker lost; the reaper will recover them)")
    if counts.get("DEAD"):
        flags.append(f"{counts['DEAD']} dead-lettered job(s) need attention")
    if free < 500 * 1024 * 1024:
        flags.append("less than 500 MB of disk space left")
    if worker_threads == 0:
        flags.append("no worker threads running")
    last_backup = max((p.stat().st_mtime for p in (settings.home / "backups").glob("factory-*.db")), default=None)
    return {
        "ok": not problems, "flags": flags, "jobs": counts, "queue_wait_seconds": round(now - oldest, 1) if oldest else 0.0,
        "expired_leases": expired, "disk_free_mb": free // (1024 * 1024), "integrity_problems": problems, "worker_threads": worker_threads,
        "last_backup_age_hours": round((now - last_backup) / 3600, 1) if last_backup else None,
        "backup_note": None if last_backup else "no backup has been taken yet",
    }


def backup(db: Database, settings: Settings, keep: int = 7, now: float | None = None) -> Path:
    """Consistent online copy of the database using SQLite's backup API (safe while workers are writing). Secrets
    (the admin token) are never included. Artifact files are not copied: they are referenced by path and are
    regenerable from the database record or must be backed up separately (see docs)."""
    out = settings.home / "backups"
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now or time.time()))
    dst = out / f"factory-{stamp}.db"
    n = 1
    while dst.exists():
        dst = out / f"factory-{stamp}-{n}.db"
        n += 1
    target = sqlite3.connect(dst)
    try:
        db.conn().backup(target)
    finally:
        target.close()
    problems = integrity(dst)
    if problems:
        dst.unlink(missing_ok=True)
        raise RuntimeError("backup failed verification: " + "; ".join(problems))
    for old in sorted(out.glob("factory-*.db"))[:-keep]:
        old.unlink(missing_ok=True)
    return dst


def restore(backup_path: Path, target_db: Path, force: bool = False) -> None:
    """Verify a backup and copy it to `target_db`. Refuses to overwrite an existing database unless force=True
    (stop the server first). The previous file is kept as <name>.before-restore."""
    problems = integrity(backup_path)
    if problems:
        raise ValueError("backup is not healthy: " + "; ".join(problems))
    if target_db.exists():
        if not force:
            raise FileExistsError(f"{target_db} exists; pass force=True after stopping the server")
        shutil.copyfile(target_db, target_db.with_suffix(".before-restore"))
        for ext in ("-wal", "-shm"):
            Path(str(target_db) + ext).unlink(missing_ok=True)
    shutil.copyfile(backup_path, target_db)
    if integrity(target_db):
        raise RuntimeError("restored database failed verification")

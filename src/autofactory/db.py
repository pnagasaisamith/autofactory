"""SQLite access: one connection per thread, explicit short transactions, versioned migrations."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_V1 = """
CREATE TABLE projects(
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  status TEXT NOT NULL,
  priority INTEGER NOT NULL DEFAULT 3,
  paused INTEGER NOT NULL DEFAULT 0,
  cancelled INTEGER NOT NULL DEFAULT 0,
  publishing_preference TEXT,
  idea_json TEXT NOT NULL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE jobs(
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  stage TEXT NOT NULL,
  status TEXT NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL,
  timeout_s REAL NOT NULL,
  run_after REAL NOT NULL,
  lease_expires REAL,
  worker_id TEXT,
  idempotency_key TEXT NOT NULL UNIQUE,
  last_error TEXT,
  blocked_reason TEXT,
  created_at REAL NOT NULL,
  started_at REAL,
  finished_at REAL,
  updated_at REAL NOT NULL
);
CREATE INDEX idx_jobs_claim ON jobs(status, run_after);
CREATE INDEX idx_jobs_project ON jobs(project_id);
CREATE TABLE artifacts(
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  job_id TEXT,
  kind TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  bytes INTEGER NOT NULL,
  schema_name TEXT NOT NULL,
  proof_level TEXT NOT NULL DEFAULT 'Generated',
  verified_at REAL NOT NULL,
  created_at REAL NOT NULL,
  UNIQUE(project_id, kind)
);
CREATE TABLE events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  project_id TEXT,
  job_id TEXT,
  level TEXT NOT NULL,
  source TEXT NOT NULL,
  message TEXT NOT NULL,
  data_json TEXT
);
CREATE INDEX idx_events_project ON events(project_id, id);
CREATE TABLE questions(
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  job_id TEXT,
  text TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'OPEN',
  answer TEXT,
  created_at REAL NOT NULL,
  answered_at REAL
);
CREATE TABLE cost_records(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  project_id TEXT,
  job_id TEXT,
  provider TEXT NOT NULL,
  model TEXT,
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  usd REAL NOT NULL DEFAULT 0,
  estimated INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

SCHEMA_V2 = """
CREATE TABLE approvals(
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  job_id TEXT,
  action TEXT NOT NULL,
  summary TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'PENDING',
  requested_at REAL NOT NULL,
  decided_at REAL,
  UNIQUE(project_id, action)
);
CREATE TABLE publications(
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  kind TEXT NOT NULL,
  target TEXT NOT NULL,
  external_id TEXT,
  url TEXT,
  status TEXT NOT NULL,
  idempotency_key TEXT NOT NULL UNIQUE,
  detail_json TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE content_items(
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  platform TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'reel',
  status TEXT NOT NULL,
  title TEXT,
  caption TEXT,
  hashtags_json TEXT,
  media_path TEXT,
  media_sha256 TEXT,
  package_sha256 TEXT,
  campaign_ref TEXT NOT NULL,
  scheduled_for REAL,
  external_id TEXT,
  url TEXT,
  last_error TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX idx_content_status ON content_items(status, scheduled_for);
CREATE TABLE metrics(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  content_id TEXT NOT NULL REFERENCES content_items(id),
  name TEXT NOT NULL,
  value REAL,
  source TEXT NOT NULL
)
"""

SCHEMA_V3 = """
CREATE TABLE leads(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  business TEXT,
  contact TEXT NOT NULL,
  consent INTEGER NOT NULL,
  source TEXT NOT NULL,
  project_id TEXT REFERENCES projects(id),
  campaign_ref TEXT,
  problem TEXT,
  requested_features TEXT,
  budget_text TEXT,
  stage TEXT NOT NULL DEFAULT 'NEW',
  next_followup REAL,
  notes TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX idx_leads_stage ON leads(stage);
CREATE TABLE lead_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  lead_id TEXT NOT NULL REFERENCES leads(id),
  kind TEXT NOT NULL,
  detail TEXT
);
CREATE TABLE proposals(
  id TEXT PRIMARY KEY,
  lead_id TEXT NOT NULL REFERENCES leads(id),
  status TEXT NOT NULL DEFAULT 'DRAFT',
  scope_json TEXT NOT NULL,
  price_inr INTEGER,
  owner_approved INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE money(
  id TEXT PRIMARY KEY,
  ts REAL NOT NULL,
  kind TEXT NOT NULL,
  lead_id TEXT REFERENCES leads(id),
  project_id TEXT REFERENCES projects(id),
  amount_inr INTEGER NOT NULL,
  note TEXT
)
"""

MIGRATIONS = [SCHEMA_V1, SCHEMA_V2, SCHEMA_V3]


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.Lock()
        self._migrate()

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._open()
            self._local.conn = c
        return c

    def _open(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, isolation_level=None, timeout=15, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA busy_timeout=15000")
        return c

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Write transaction. BEGIN IMMEDIATE takes the write lock up front, so claims cannot race."""
        # Threads in this process queue on a Python lock instead of spinning in SQLite's busy handler, which can
        # starve a writer for seconds under load (a starved worker would miss its lease). Other processes still
        # coordinate through SQLite's own lock and busy_timeout.
        with self._write_lock:
            c = self.conn()
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
            except BaseException:
                c.execute("ROLLBACK")
                raise
            else:
                c.execute("COMMIT")

    def _migrate(self) -> None:
        with self.tx() as c:
            version = c.execute("PRAGMA user_version").fetchone()[0]
            for i, script in enumerate(MIGRATIONS[version:], start=version + 1):
                for stmt in filter(None, (s.strip() for s in script.split(";\n"))):
                    c.execute(stmt)
                c.execute(f"PRAGMA user_version={i}")

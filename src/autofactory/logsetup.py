"""Structured JSON-lines logging to data/logs/factory.jsonl. Messages are redacted before they get here."""

from __future__ import annotations

import json
import logging
import logging.handlers
import time

from .config import Settings
from .redact import redact


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + "Z",
            "level": record.levelname,
            "msg": redact(record.getMessage()),
        }
        for k in ("project_id", "job_id", "source", "data"):
            v = getattr(record, k, None)
            if v:
                entry[k] = v
        if record.exc_info:
            entry["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(entry)


def setup(settings: Settings) -> None:
    logger = logging.getLogger("autofactory")
    if getattr(logger, "_configured", False):
        return
    settings.ensure_dirs()
    fh = logging.handlers.RotatingFileHandler(
        settings.logs_dir / "factory.jsonl", maxBytes=5_000_000, backupCount=3, encoding="utf-8"
    )
    fh.setFormatter(JsonFormatter())
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(fh)
    logger.addHandler(sh)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger._configured = True  # type: ignore[attr-defined]

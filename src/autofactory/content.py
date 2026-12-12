"""Content queue, calendar and publishing (Modules I/J). One adapter per platform; a failure in one never breaks others.

States: READY_TO_PUBLISH -> (owner approves) APPROVED -> SCHEDULED -> PUBLISHING -> PUBLISHED | FAILED (retry) | REJECTED.
If the platform is not configured the item stays READY_TO_PUBLISH with the reasons and a notification: never a false success.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from . import store
from .adapters.instagram import InstagramPublisher
from .agents import BlockedError, PermanentError
from .agents.reel import BANNED
from .config import Settings
from .db import Database

SLOT_WEEKDAYS = {3: (1, 3, 5), 4: (1, 3, 5, 6)}  # Tue Thu Sat (Sun): DEFAULT slots, not data-driven until metrics exist
SLOT_HOUR_UTC = 13
METRICS = ["views", "reach", "likes", "comments", "saved", "shares"]
ACTION_PREFIX = "publish_post:"


def apply_approval_decision(c, project_id: str, action: str, approved: bool) -> None:
    """Called inside Coordinator.decide_approval's transaction for content approvals."""
    if action.startswith(ACTION_PREFIX):
        cid = action[len(ACTION_PREFIX):]
        c.execute("UPDATE content_items SET status=?, updated_at=? WHERE id=? AND status IN ('READY_TO_PUBLISH','AWAITING_APPROVAL')",
                  ("APPROVED" if approved else "REJECTED", time.time(), cid))


class ContentService:
    def __init__(self, db: Database, settings: Settings, publisher=None):
        self.db, self.s = db, settings
        self.publisher = publisher or InstagramPublisher(settings)

    # ---- reads ----
    def list_items(self) -> list[dict[str, Any]]:
        rows = store.rows(self.db.conn().execute("SELECT * FROM content_items ORDER BY created_at DESC"))
        for r in rows:
            r["hashtags"] = json.loads(r.pop("hashtags_json") or "[]")
        return rows

    def get(self, cid: str) -> dict[str, Any]:
        r = self.db.conn().execute("SELECT * FROM content_items WHERE id=?", (cid,)).fetchone()
        if r is None:
            raise KeyError(cid)
        return dict(r)

    def _set(self, c, cid: str, status: str, **fields) -> None:
        sets = ", ".join(f"{k}=?" for k in fields)
        c.execute(f"UPDATE content_items SET status=?, updated_at=?{', ' + sets if sets else ''} WHERE id=?", (status, time.time(), *fields.values(), cid))

    def notify(self, c, kind: str, message: str, project_id: str | None = None) -> None:
        store.log_event(c, "warning", "notify", f"[{kind}] {message}", project_id)
        with open(self.s.home / "notifications.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "kind": kind, "message": message, "project_id": project_id}) + "\n")

    # ---- owner actions ----
    def request_approval(self, cid: str) -> str:
        item = self.get(cid)
        if item["status"] != "READY_TO_PUBLISH":
            raise ValueError(f"item is {item['status']}, not READY_TO_PUBLISH")
        action = ACTION_PREFIX + cid
        summary = (f"Publish this reel to {item['platform']}. Caption: {item['caption'][:300]} "
                   "Note: the voice is a stock text-to-speech voice, NOT the owner's authorised voice; confirm that is acceptable.")
        with self.db.tx() as c:
            c.execute("INSERT OR IGNORE INTO approvals(id,project_id,job_id,action,summary,requested_at) VALUES(?,?,?,?,?,?)",
                      ("apr_" + uuid.uuid4().hex[:8], item["project_id"], None, action, summary, time.time()))
            self._set(c, cid, "AWAITING_APPROVAL")
            store.log_event(c, "info", "content", f"Approval requested to publish {cid}", item["project_id"])
            return c.execute("SELECT id FROM approvals WHERE project_id=? AND action=?", (item["project_id"], action)).fetchone()["id"]

    def edit_caption(self, cid: str, caption: str) -> None:
        item = self.get(cid)
        if item["status"] in ("PUBLISHING", "PUBLISHED"):
            raise ValueError("already published or publishing")
        low = caption.lower()
        bad = [b for b in BANNED if b in low]
        if bad or re.search(r"https?://", caption) or len(caption) > 2200:
            raise ValueError(f"caption rejected (exaggerated claim, link or length): {bad}")
        with self.db.tx() as c:
            self._set(c, cid, item["status"], caption=caption)
            store.log_event(c, "info", "content", f"Caption edited for {cid}", item["project_id"])

    def schedule(self, cid: str, when: float) -> None:
        item = self.get(cid)
        if item["status"] not in ("APPROVED", "SCHEDULED"):
            raise ValueError(f"item is {item['status']}; it must be APPROVED by the owner before scheduling")
        with self.db.tx() as c:
            self._set(c, cid, "SCHEDULED", scheduled_for=when, last_error=None)
            store.log_event(c, "info", "content", f"{cid} scheduled for {datetime.fromtimestamp(when, UTC).isoformat()}", item["project_id"])

    def unschedule(self, cid: str) -> None:
        item = self.get(cid)
        if item["status"] != "SCHEDULED":
            raise ValueError("not scheduled")
        with self.db.tx() as c:
            self._set(c, cid, "APPROVED", scheduled_for=None)

    def retry(self, cid: str) -> None:
        item = self.get(cid)
        if item["status"] != "FAILED":
            raise ValueError("only FAILED items can be retried")
        with self.db.tx() as c:
            self._set(c, cid, "SCHEDULED", scheduled_for=time.time(), last_error=None)

    def plan_calendar(self, per_week: int = 3, now: float | None = None) -> list[dict[str, Any]]:
        """Assign default slots to APPROVED, unscheduled items. Only existing approved content is scheduled: no filler."""
        per_week = max(1, min(4, per_week))
        now = now or time.time()
        days = SLOT_WEEKDAYS[4] if per_week >= 4 else SLOT_WEEKDAYS[3][:per_week]
        taken = {r["scheduled_for"] for r in self.db.conn().execute("SELECT scheduled_for FROM content_items WHERE status IN ('SCHEDULED','PUBLISHING')") if r["scheduled_for"]}
        seen_media = {r["media_sha256"] for r in self.db.conn().execute("SELECT media_sha256 FROM content_items WHERE status IN ('SCHEDULED','PUBLISHING','PUBLISHED')")}
        out = []
        d = datetime.fromtimestamp(now, UTC).replace(hour=SLOT_HOUR_UTC, minute=0, second=0, microsecond=0)
        for item in store.rows(self.db.conn().execute("SELECT * FROM content_items WHERE status='APPROVED' AND scheduled_for IS NULL ORDER BY created_at")):
            if item["media_sha256"] in seen_media:
                continue  # never queue the same video twice
            while d.weekday() not in days or d.timestamp() <= now or d.timestamp() in taken:
                d += timedelta(days=1)
            self.schedule(item["id"], d.timestamp())
            taken.add(d.timestamp())
            seen_media.add(item["media_sha256"])
            out.append({"id": item["id"], "scheduled_for": d.timestamp()})
        return out

    # ---- publishing ----
    def publish_due(self, now: float | None = None) -> list[tuple[str, str]]:
        now = now or time.time()
        due = [r["id"] for r in self.db.conn().execute("SELECT id FROM content_items WHERE status='SCHEDULED' AND scheduled_for<=? ORDER BY scheduled_for", (now,))]
        return [(cid, self.publish_one(cid)) for cid in due]

    def publish_one(self, cid: str) -> str:
        item = self.get(cid)
        key = f"post:{cid}"
        approved = self.db.conn().execute("SELECT status FROM approvals WHERE project_id=? AND action=?", (item["project_id"], ACTION_PREFIX + cid)).fetchone()
        if item["status"] not in ("SCHEDULED", "PUBLISHING") or not approved or approved["status"] != "APPROVED":
            return "skipped"
        blockers = self.publisher.blockers(item)
        if blockers:  # degraded mode: keep the asset, say why, tell the owner; never report success
            with self.db.tx() as c:
                self._set(c, cid, "READY_TO_PUBLISH", last_error="BLOCKED: " + "; ".join(blockers), scheduled_for=None)
                self.notify(c, "publish_blocked", f"{cid} is ready but cannot be published: " + "; ".join(blockers), item["project_id"])
            return "blocked"
        with self.db.tx() as c:
            c.execute("INSERT OR IGNORE INTO publications(id,project_id,kind,target,status,idempotency_key,detail_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                      ("pub_" + uuid.uuid4().hex[:10], item["project_id"], "post", "instagram", "PENDING", key, "{}", time.time(), time.time()))
            self._set(c, cid, "PUBLISHING")
        pub = dict(self.db.conn().execute("SELECT * FROM publications WHERE idempotency_key=?", (key,)).fetchone())
        detail = json.loads(pub["detail_json"] or "{}")
        if pub["status"] == "PUBLISHED":  # already done (e.g. a crash after the API call but before the item update)
            with self.db.tx() as c:
                self._set(c, cid, "PUBLISHED", url=pub["url"], external_id=pub["external_id"])
            return "published"

        def save(**kw):
            detail.update(kw)
            with self.db.tx() as c:
                c.execute("UPDATE publications SET detail_json=?, updated_at=? WHERE id=?", (json.dumps(detail), time.time(), pub["id"]))

        try:
            if not self.publisher.quota_ok():
                raise RuntimeError("Instagram 24-hour publishing quota reached; will retry")
            if "container" not in detail:
                save(container=self.publisher.create_container(item, item["caption"]))  # saved at once so a retry resumes it
            self.publisher.wait_finished(detail["container"])
            if "media_id" not in detail:
                dup = self.publisher.already_posted(item["caption"])
                save(media_id=dup["id"] if dup else self.publisher.publish_container(detail["container"]))
            url = self.publisher.permalink(detail["media_id"])
            if not url:
                raise RuntimeError("published but could not verify the permalink; will retry verification")
        except BlockedError as e:
            return self._fail(cid, item, f"BLOCKED: {e}", "READY_TO_PUBLISH")
        except PermanentError as e:
            return self._fail(cid, item, str(e), "FAILED")
        except Exception as e:  # noqa: BLE001 - transient: stay SCHEDULED, retry on the next tick
            return self._fail(cid, item, f"transient: {e}", "SCHEDULED")
        with self.db.tx() as c:
            c.execute("UPDATE publications SET status='PUBLISHED', external_id=?, url=?, updated_at=? WHERE id=?", (detail["media_id"], url, time.time(), pub["id"]))
            self._set(c, cid, "PUBLISHED", url=url, external_id=detail["media_id"], last_error=None)
            store.log_event(c, "info", "content", f"{cid} published and verified: {url}", item["project_id"])
        return "published"

    def _fail(self, cid: str, item: dict, error: str, status: str) -> str:
        with self.db.tx() as c:
            self._set(c, cid, status, last_error=error[:400])
            self.notify(c, "publish_problem", f"{cid}: {error[:200]} -> {status}", item["project_id"])
        return status.lower()

    # ---- metrics (observed vs unavailable) ----
    def collect_metrics(self, cid: str) -> dict[str, float | None]:
        item = self.get(cid)
        if item["status"] != "PUBLISHED" or not item["external_id"]:
            raise ValueError("only published items have metrics")
        got = self.publisher.insights(item["external_id"], METRICS)
        with self.db.tx() as c:
            for name, v in got.items():
                c.execute("INSERT INTO metrics(ts,content_id,name,value,source) VALUES(?,?,?,?,?)", (time.time(), cid, name, v, "instagram_api" if v is not None else "unavailable"))
        return got

    def metrics_summary(self, cid: str) -> dict[str, dict[str, Any]]:
        out = {}
        for r in self.db.conn().execute("SELECT name, value, source, MAX(ts) ts FROM metrics WHERE content_id=? GROUP BY name", (cid,)):
            out[r["name"]] = {"value": r["value"], "source": r["source"]}
        return out

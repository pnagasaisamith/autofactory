"""HTTP API + the control-centre UI. Loopback only; every /api call needs the per-install token."""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from . import analytics, logsetup, ops, store
from .config import Settings
from .content import ContentService
from .db import Database
from .leads import LeadIn, LeadService
from .models import IdeaIn
from .pipeline import Coordinator
from .worker import Worker

UI_FILE = Path(__file__).parent / "ui" / "index.html"
MAX_BODY = 64 * 1024
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


class RateLimiter:
    def __init__(self, limit: int, per_seconds: float):
        self.limit, self.per, self.hits, self.lock = limit, per_seconds, deque(), threading.Lock()

    def allow(self) -> bool:
        now = time.monotonic()
        with self.lock:
            while self.hits and now - self.hits[0] > self.per:
                self.hits.popleft()
            if len(self.hits) >= self.limit:
                return False
            self.hits.append(now)
            return True


class AnswerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_id: str = Field(max_length=40)
    answer: str = Field(min_length=1, max_length=2000)


class ScheduleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    when: float


class PriceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    price_inr: int = Field(gt=0, le=100_000_000)


class MoneyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    amount_inr: int = Field(gt=0, le=100_000_000)
    lead_id: str | None = None
    project_id: str | None = None
    note: str = Field(default="", max_length=200)


class CaptionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    caption: str = Field(min_length=1, max_length=2200)


def create_app(settings: Settings | None = None, start_workers: bool = True) -> FastAPI:
    settings = settings or Settings.from_env()
    logsetup.setup(settings)
    db = Database(settings.db_path)
    coord = Coordinator(db, settings)
    worker = Worker(db, settings, coord)
    token = settings.admin_token()
    limiter = RateLimiter(30, 60)

    content_svc = ContentService(db, settings)
    stop_sched = threading.Event()

    def scheduler() -> None:
        while not stop_sched.wait(30):
            try:
                content_svc.publish_due()
            except Exception:  # noqa: BLE001 - one bad tick must not kill the scheduler
                logging.getLogger("autofactory").exception("content scheduler error")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_workers:
            worker.start()
            threading.Thread(target=scheduler, daemon=True, name="content-scheduler").start()
        yield
        stop_sched.set()
        worker.stop()

    app = FastAPI(title="Automation Factory", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db, app.state.coord, app.state.worker, app.state.settings = db, coord, worker, settings

    @app.middleware("http")
    async def guard(request: Request, call_next):
        raw = request.headers.get("host", "")
        host = raw.split("]")[0] + "]" if raw.startswith("[") else raw.split(":")[0]
        if host not in ALLOWED_HOSTS:
            return JSONResponse({"detail": "host not allowed"}, status_code=403)
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            return JSONResponse({"detail": "request too large"}, status_code=413)
        return await call_next(request)

    def auth(x_factory_token: str = Header(default="")) -> None:
        if not secrets.compare_digest(x_factory_token.encode(), token.encode()):
            raise HTTPException(401, "missing or invalid token")

    api = [Depends(auth)]

    @app.get("/", response_class=HTMLResponse)
    def ui() -> str:
        return UI_FILE.read_text(encoding="utf-8").replace("__FACTORY_TOKEN__", token)

    @app.get("/api/health")
    def health() -> dict:
        return {"ok": True, "worker_threads": len(worker._threads), "llm_provider": settings.llm_provider}

    @app.get("/api/overview", dependencies=api)
    def overview() -> dict:
        return coord.overview()

    @app.post("/api/projects", status_code=201, dependencies=api)
    def create_project(idea: IdeaIn) -> dict:
        if not limiter.allow():
            raise HTTPException(429, "too many submissions; wait a minute")
        return coord.submit_idea(idea)

    @app.get("/api/projects", dependencies=api)
    def list_projects() -> list:
        return coord.list_projects()

    def _project(project_id: str) -> dict:
        p = coord.get_project(project_id)
        if p is None:
            raise HTTPException(404, "project not found")
        return p

    @app.get("/api/projects/{project_id}", dependencies=api)
    def get_project(project_id: str) -> dict:
        return _project(project_id)

    @app.get("/api/projects/{project_id}/events", dependencies=api)
    def project_events(project_id: str, after: int = 0) -> list:
        _project(project_id)
        return store.list_events(db.conn(), project_id, after)

    @app.get("/api/projects/{project_id}/artifacts/{artifact_id}", dependencies=api)
    def artifact(project_id: str, artifact_id: str) -> dict:
        content = coord.artifact_content(project_id, artifact_id)
        if content is None:
            raise HTTPException(404, "artifact not found")
        return content

    @app.get("/api/projects/{project_id}/package", dependencies=api)
    def package(project_id: str):
        _project(project_id)
        path = coord.package_path(project_id)
        if path is None:
            raise HTTPException(404, "no verified package yet")
        return FileResponse(path, media_type="application/zip", filename=path.name)

    @app.post("/api/projects/{project_id}/answer", dependencies=api)
    def answer(project_id: str, body: AnswerIn) -> dict:
        _project(project_id)
        try:
            coord.answer_question(project_id, body.question_id, body.answer)
        except KeyError:
            raise HTTPException(404, "no such open question") from None
        return _project(project_id)

    @app.post("/api/projects/{project_id}/pause", dependencies=api)
    def pause(project_id: str) -> dict:
        _project(project_id)
        coord.set_project_paused(project_id, True)
        return _project(project_id)

    @app.post("/api/projects/{project_id}/resume", dependencies=api)
    def resume(project_id: str) -> dict:
        _project(project_id)
        coord.set_project_paused(project_id, False)
        return _project(project_id)

    @app.post("/api/projects/{project_id}/cancel", dependencies=api)
    def cancel_project(project_id: str) -> dict:
        _project(project_id)
        coord.cancel_project(project_id)
        return _project(project_id)

    @app.get("/api/approvals", dependencies=api)
    def approvals(status: str | None = None) -> list:
        return coord.list_approvals(status.upper() if status else None)

    @app.post("/api/approvals/{approval_id}/{decision}", dependencies=api)
    def decide(approval_id: str, decision: str) -> dict:
        if decision not in ("approve", "reject"):
            raise HTTPException(404, "decision must be approve or reject")
        if not coord.decide_approval(approval_id, decision == "approve"):
            raise HTTPException(409, "approval not found or already decided")
        return {"ok": True}

    # ---- operations and analytics (Phase 7) ----
    @app.get("/api/health/detail", dependencies=api)
    def health_detail() -> dict:
        return ops.health(db, settings, len(worker._threads))

    @app.post("/api/backup", dependencies=api)
    def backup_now() -> dict:
        p = ops.backup(db, settings)
        return {"file": p.name, "bytes": p.stat().st_size}

    @app.get("/api/analytics", dependencies=api)
    def analytics_report() -> dict:
        return analytics.report(db, LeadService(db, settings))

    # ---- leads and revenue (Phase 6) ----
    lead_svc = LeadService(db, settings)
    lead_limiter = RateLimiter(20, 60)

    @app.post("/lead/{campaign_ref}", status_code=201)
    def public_lead(campaign_ref: str, lead: LeadIn) -> dict:
        """Authorised intake form target. Unauthenticated by design (a website form posts here) but rate limited,
        size limited, consent-required and loopback-only unless the owner deliberately exposes it."""
        if not lead_limiter.allow():
            raise HTTPException(429, "too many submissions")
        got = lead_svc.capture(lead, "form", campaign_ref if campaign_ref != "direct" else None)
        return {"received": True, "id": got["id"]}

    def _lead(fn, *args):
        try:
            return fn(*args)
        except KeyError:
            raise HTTPException(404, "not found") from None
        except ValueError as e:
            raise HTTPException(409, str(e)) from None

    @app.post("/api/leads", status_code=201, dependencies=api)
    def lead_create(lead: LeadIn, source: str = "manual", campaign_ref: str | None = None) -> dict:
        return lead_svc.capture(lead, source[:40], campaign_ref)

    @app.get("/api/leads", dependencies=api)
    def lead_list(stage: str | None = None) -> list:
        return lead_svc.list(stage)

    @app.get("/api/leads/{lid}", dependencies=api)
    def lead_get(lid: str) -> dict:
        return _lead(lead_svc.get, lid)

    @app.get("/api/leads/{lid}/assist", dependencies=api)
    def lead_assist(lid: str) -> dict:
        return _lead(lead_svc.assist, lid)

    @app.get("/api/leads/{lid}/trace", dependencies=api)
    def lead_trace(lid: str) -> dict:
        return _lead(lead_svc.trace, lid)

    @app.post("/api/leads/{lid}/stage/{stage}", dependencies=api)
    def lead_stage(lid: str, stage: str) -> dict:
        _lead(lead_svc.set_stage, lid, stage.upper())
        return {"ok": True}

    @app.post("/api/leads/{lid}/followup", dependencies=api)
    def lead_followup(lid: str, body: ScheduleIn) -> dict:
        _lead(lead_svc.set_followup, lid, body.when)
        return {"ok": True}

    @app.post("/api/leads/{lid}/proposal", dependencies=api)
    def lead_proposal(lid: str) -> dict:
        return _lead(lead_svc.draft_proposal, lid)

    @app.post("/api/proposals/{pid}/price", dependencies=api)
    def proposal_price(pid: str, body: PriceIn) -> dict:
        _lead(lead_svc.set_price, pid, body.price_inr)
        return {"ok": True}

    @app.post("/api/proposals/{pid}/approve", dependencies=api)
    def proposal_approve(pid: str) -> dict:
        _lead(lead_svc.approve_proposal, pid)
        return {"ok": True}

    @app.post("/api/proposals/{pid}/mark-sent", dependencies=api)
    def proposal_sent(pid: str) -> dict:
        _lead(lead_svc.mark_sent, pid)
        return {"ok": True}

    @app.post("/api/money", status_code=201, dependencies=api)
    def money_add(body: MoneyIn) -> dict:
        return {"id": _lead(lead_svc.record_money, body.kind, body.amount_inr, body.lead_id, body.project_id, body.note)}

    @app.get("/api/revenue", dependencies=api)
    def revenue() -> dict:
        return lead_svc.revenue_report()

    @app.get("/api/followups", dependencies=api)
    def followups() -> list:
        return lead_svc.due_followups()

    # ---- content queue (Phase 5) ----
    def _content(fn, *args):
        try:
            return fn(*args)
        except KeyError:
            raise HTTPException(404, "content item not found") from None
        except ValueError as e:
            raise HTTPException(409, str(e)) from None

    @app.get("/api/content", dependencies=api)
    def content_list() -> list:
        return content_svc.list_items()

    @app.post("/api/content/plan", dependencies=api)
    def content_plan(per_week: int = 3) -> list:
        return content_svc.plan_calendar(per_week)

    @app.post("/api/content/run-due", dependencies=api)
    def content_run_due() -> list:
        return content_svc.publish_due()

    @app.post("/api/content/{cid}/request-approval", dependencies=api)
    def content_request_approval(cid: str) -> dict:
        return {"approval_id": _content(content_svc.request_approval, cid)}

    @app.post("/api/content/{cid}/schedule", dependencies=api)
    def content_schedule(cid: str, body: ScheduleIn) -> dict:
        _content(content_svc.schedule, cid, body.when)
        return {"ok": True}

    @app.post("/api/content/{cid}/unschedule", dependencies=api)
    def content_unschedule(cid: str) -> dict:
        _content(content_svc.unschedule, cid)
        return {"ok": True}

    @app.post("/api/content/{cid}/retry", dependencies=api)
    def content_retry(cid: str) -> dict:
        _content(content_svc.retry, cid)
        return {"ok": True}

    @app.post("/api/content/{cid}/caption", dependencies=api)
    def content_caption(cid: str, body: CaptionIn) -> dict:
        _content(content_svc.edit_caption, cid, body.caption)
        return {"ok": True}

    @app.post("/api/content/{cid}/collect-metrics", dependencies=api)
    def content_collect(cid: str) -> dict:
        return _content(content_svc.collect_metrics, cid)

    @app.get("/api/content/{cid}/metrics", dependencies=api)
    def content_metrics(cid: str) -> dict:
        return content_svc.metrics_summary(cid)

    @app.get("/api/publications", dependencies=api)
    def publications() -> list:
        return store.rows(db.conn().execute("SELECT * FROM publications ORDER BY created_at DESC"))

    @app.post("/api/jobs/{job_id}/retry", dependencies=api)
    def retry_job(job_id: str) -> dict:
        if not coord.retry_job(job_id):
            raise HTTPException(409, "only DEAD or CANCELLED jobs can be retried")
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/cancel", dependencies=api)
    def cancel_job(job_id: str) -> dict:
        if not coord.cancel_job(job_id):
            raise HTTPException(409, "job is not cancellable")
        return {"ok": True}

    @app.post("/api/control/{action}", dependencies=api)
    def control(action: str) -> dict:
        table = {
            "pause-all": ("global_paused", True),
            "resume-all": ("global_paused", False),
            "emergency-stop": ("emergency_stop", True),
            "clear-emergency-stop": ("emergency_stop", False),
        }
        if action not in table:
            raise HTTPException(404, "unknown control")
        coord.set_global(*table[action])
        return coord.overview()["controls"]

    @app.get("/api/events", dependencies=api)
    def recent_events(after: int = 0) -> list:
        return store.list_events(db.conn(), None, after, 100)

    return app

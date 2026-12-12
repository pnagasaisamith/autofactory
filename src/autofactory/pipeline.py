"""Stage graph and the Coordinator: the only place that changes project/job state as a unit."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from . import artifacts, content, jobs, store, templates
from .agents import (
    AgentContext,
    BlockedError,
    HandlerResult,
    demo,
    design,
    docs,
    generation,
    heuristic,
    llm,
    reel,
    release,
    testing,
)
from .config import Settings
from .db import Database
from .models import STAGE_OUTPUT_MODELS, IdeaIn
from .redact import redact_text


class VerificationError(Exception):
    """The stage produced output but it did not pass verification, so the stage did not succeed."""


@dataclass
class StageDef:
    name: str
    title: str
    phase: int
    built: bool = False
    synthetic: bool = False  # no job; done at submission
    module: bool = False  # ongoing service driven by the API/scheduler, not a per-project job
    embedded_in: str | None = None  # runs inside another stage's job; shown from that stage's report
    next: str | None = None
    needs: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()  # loaded when present, not required
    max_attempts: int = 3
    timeout_s: float = 120.0
    handlers: dict[str, Callable[[AgentContext], HandlerResult]] = field(default_factory=dict)
    verify: Callable[[BaseModel], list[str]] = lambda out: []


def _no_secrets(out: BaseModel) -> list[str]:
    n = redact_text(out.model_dump_json())[1]
    return [f"output contains {n} secret-like string(s)"] if n else []


def _verify_requirements(out) -> list[str]:
    p = _no_secrets(out)
    if not out.confirmed_requirements:
        p.append("no confirmed requirements recorded")
    if not out.smallest_useful_v1.strip():
        p.append("smallest useful v1 is empty")
    if out.integrations and not out.required_credentials:
        p.append("integrations listed but no required credentials identified")
    ids = [a.id for a in out.assumptions]
    if len(ids) != len(set(ids)):
        p.append("duplicate assumption ids")
    return p


def _verify_brief(out) -> list[str]:
    p = _no_secrets(out)
    if not out.features:
        p.append("no features")
    if not out.acceptance_criteria:
        p.append("no acceptance criteria")
    ids = [f.id for f in out.features]
    if len(ids) != len(set(ids)):
        p.append("duplicate feature ids")
    return p


def _verify_design(out) -> list[str]:
    p = _no_secrets(out)
    if out.template_id not in templates.REGISTRY:
        p.append(f"unknown template '{out.template_id}'")
    if not out.components or not out.api_contracts:
        p.append("design has no components or API contracts")
    return p


def _verify_generation(out) -> list[str]:
    """Re-hash every generated file on disk: the manifest must describe what is really there."""
    root = Path(out.workspace)
    p = []
    if not out.files:
        return ["no files generated"]
    for f in out.files:
        fp = root / f.path
        if not fp.is_file():
            p.append(f"missing file {f.path}")
        elif hashlib.sha256(fp.read_bytes()).hexdigest() != f.sha256:
            p.append(f"hash mismatch for {f.path}")
    if not any(f.path.startswith("tests/") for f in out.files):
        p.append("package has no tests")
    return p[:10]


def _verify_test_report(out) -> list[str]:
    p = []
    if out.status == "passed":
        if out.tests_run < testing.MIN_TESTS or out.tests_failed:
            p.append("report says passed but the test counts do not support it")
        bad = [c.name for c in out.checks if c.status == "failed"]
        if bad:
            p.append(f"report says passed but checks failed: {bad}")
        if out.proof_level != "Tested locally":
            p.append("a passing local run must be labelled 'Tested locally', nothing stronger")
    elif not out.escalation:
        p.append("escalated report must say why")
    if len(out.repair_rounds) > out.max_repairs:
        p.append("repair rounds exceed the configured limit")
    return p


def _verify_package(out) -> list[str]:
    zp = Path(out.zip_path)
    if not zp.is_file():
        return ["package zip is missing"]
    data = zp.read_bytes()
    p = []
    if hashlib.sha256(data).hexdigest() != out.zip_sha256:
        p.append("zip hash mismatch")
    with zipfile.ZipFile(zp) as z:
        names = set(z.namelist())
        missing = [n for n in docs.REQUIRED_IN_ZIP if n not in names]
        if missing:
            p.append(f"zip is missing {missing}")
        secrets = sum(redact_text(z.read(n).decode("utf-8", "replace"))[1] for n in names if n.endswith((".py", ".md", ".json", ".txt", ".jsonl", ".example")))
        if secrets:
            p.append(f"zip contains {secrets} secret-like string(s)")
        if "README.md" in names and "tested locally" not in z.read("README.md").decode("utf-8").lower():
            p.append("README does not state the proven status")
    if out.regression.status != "passed":
        p.append("regression on the final tree did not pass")
    return p


def _verify_quality_review(out) -> list[str]:
    p = _no_secrets(out)
    if not out.checks:
        p.append("quality review ran no checks")
    if out.verdict == "ready" and any(c.status == "failed" for c in out.checks):
        p.append("verdict 'ready' contradicts a failed check")
    return p


RELEASE_PROOF = {"Tested locally", "Tested against a mock only", "Deployed", "Verified in production"}


def _verify_release(out) -> list[str]:
    p = _no_secrets(out)
    if not Path(out.local_repo, ".git").exists():
        p.append("local release repo is missing")
    if out.status == "PUBLISHED" and not (out.verified and out.url):
        p.append("PUBLISHED requires a verified remote and a URL")
    if out.status == "READY_TO_PUBLISH" and (out.url or out.verified):
        p.append("READY_TO_PUBLISH must not carry a URL or verified flag")
    if out.proof_level not in RELEASE_PROOF:
        p.append(f"unknown proof level '{out.proof_level}'")
    return p


def _verify_demo(out) -> list[str]:
    p = []
    shot = Path(out.screenshot_path)
    if not shot.is_file() or hashlib.sha256(shot.read_bytes()).hexdigest() != out.screenshot_sha256:
        p.append("demo screenshot missing or changed")
    if not Path(out.transcript_path).is_file():
        p.append("demo transcript missing")
    bad = [c.name for c in out.checks if c.status != "passed"]
    if bad:
        p.append(f"demo checks failed: {bad}")
    return p


def _verify_reel(out) -> list[str]:
    p = _no_secrets(out)
    v = Path(out.video_path)
    if not v.is_file() or hashlib.sha256(v.read_bytes()).hexdigest() != out.video_sha256:
        p.append("video missing or hash mismatch")
    if out.status == "READY_TO_PUBLISH" and any(c.status != "passed" for c in out.qc):
        p.append("READY_TO_PUBLISH contradicts a failed QC check")
    if out.status == "FAILED_QC" and not out.escalation:
        p.append("failed QC must carry an escalation reason")
    if out.voice.get("is_owner_voice") is not False and "owner_voice_status" not in out.voice:
        p.append("voice provenance must be stated")
    return p


_FUTURE = [
    ("social_publish", "Social publishing", 5),
    ("lead_capture", "Lead capture", 6),
    ("conversion", "Client conversion", 6),
    ("analytics", "Performance analysis", 6),
    ("improvement", "Improvement", 7),
]

STAGES: list[StageDef] = [
    StageDef("intake", "Idea intake", 1, built=True, synthetic=True, next="requirements"),
    StageDef(
        "requirements",
        "Requirements",
        1,
        built=True,
        next="research_prd",
        handlers={"heuristic": heuristic.run_requirements, "anthropic": llm.run_requirements},
        verify=_verify_requirements,
    ),
    StageDef(
        "research_prd",
        "Product brief (PRD)",
        1,
        built=True,
        next="design",
        needs=("requirements",),
        handlers={"heuristic": heuristic.run_product_brief, "anthropic": llm.run_product_brief},
        verify=_verify_brief,
    ),
    StageDef("design", "Technical design", 2, built=True, next="generation", needs=("requirements", "research_prd"),
             max_attempts=2, timeout_s=60, handlers={"heuristic": design.run_design}, verify=_verify_design),
    StageDef("generation", "Automation generation", 2, built=True, next="build_test", needs=("design",),
             max_attempts=2, timeout_s=60, handlers={"heuristic": generation.run_generation}, verify=_verify_generation),
    StageDef("build_test", "Build and test", 2, built=True, next="documentation", needs=("design", "generation", "research_prd"),
             max_attempts=2, timeout_s=900, handlers={"heuristic": testing.run_build_test}, verify=_verify_test_report),
    # Self-repair runs inside build_test (bounded rounds, recorded in the test report); it has no job of its own.
    StageDef("self_repair", "Self-repair (inside build/test)", 2, built=True, embedded_in="build_test"),
    StageDef("documentation", "Documentation and packaging", 2, built=True, next="quality_review",
             needs=("requirements", "research_prd", "design", "build_test"), max_attempts=2, timeout_s=900,
             handlers={"heuristic": docs.run_documentation}, verify=_verify_package),
    StageDef("quality_review", "Quality review", 3, built=True, next="github_release",
             needs=("requirements", "design", "build_test", "documentation"), max_attempts=2, timeout_s=120,
             handlers={"heuristic": release.run_quality_review}, verify=_verify_quality_review),
    StageDef("github_release", "GitHub release", 3, built=True, next="demo",
             needs=("quality_review", "documentation", "design"), max_attempts=3, timeout_s=300,
             handlers={"heuristic": release.run_release}, verify=_verify_release),
    StageDef("demo", "Demo generation", 4, built=True, next="reel", needs=("documentation", "build_test"),
             max_attempts=2, timeout_s=300, handlers={"heuristic": demo.run_demo}, verify=_verify_demo),
    StageDef("reel", "Video and reel production", 4, built=True,
             needs=("demo", "documentation", "design", "build_test", "research_prd"), optional=("github_release",),
             max_attempts=2, timeout_s=900, handlers={"heuristic": reel.run_reel}, verify=_verify_reel),
    *[StageDef(n, t, ph, built=True, module=True) for n, t, ph in _FUTURE],
]
STAGE_BY_NAME = {s.name: s for s in STAGES}
BUILT_JOB_STAGES = [s.name for s in STAGES if s.built and not s.synthetic and not s.embedded_in and not s.module]


def month_start(now: float | None = None) -> float:
    t = time.gmtime(now or time.time())
    return time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, 0)) - time.timezone


class Coordinator:
    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        self._llm = None

    # ------------------------------------------------------------ intake

    def submit_idea(self, idea: IdeaIn) -> dict[str, Any]:
        """Validate, redact secrets, create the project record and enqueue the first stage."""
        raw = idea.model_dump(mode="json")
        redacted = 0

        def clean(v):
            nonlocal redacted
            if isinstance(v, str):
                t, n = redact_text(v)
                redacted += n
                return t
            if isinstance(v, list):
                return [clean(x) for x in v]
            return v

        idea = IdeaIn.model_validate({k: clean(v) for k, v in raw.items()})
        pid = "prj_" + uuid.uuid4().hex[:10]
        title = idea.title or " ".join(idea.idea.split()[:8])
        now = time.time()
        path, sha, nbytes = artifacts.write_json(self.settings, pid, "intake", 1, idea)
        req = STAGE_BY_NAME["requirements"]
        with self.db.tx() as c:
            c.execute(
                "INSERT INTO projects(id,title,status,priority,publishing_preference,idea_json,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (pid, title, "RUNNING", idea.priority,
                 idea.publishing_preference.value if idea.publishing_preference else None,
                 idea.model_dump_json(), now, now),
            )
            c.execute(
                "INSERT INTO artifacts(id,project_id,job_id,kind,version,path,sha256,bytes,schema_name,proof_level,"
                "verified_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("art_" + uuid.uuid4().hex[:10], pid, None, "intake", 1, str(path), sha, nbytes, "IdeaIn",
                 "Recorded", now, now),
            )
            jid = jobs.enqueue(c, pid, req.name, req.max_attempts, req.timeout_s, now)
            store.log_event(c, "info", "intake", "Idea received; project created", pid, None, {"title": title})
            if redacted:
                store.log_event(c, "warning", "intake", f"{redacted} secret-like string(s) redacted from the submission; never paste credentials into the form", pid)
            store.log_event(c, "info", "coordinator", "Requirements stage queued", pid, jid)
        return self.get_project(pid)

    # ------------------------------------------------------------ worker-facing

    def build_context(self, job: dict[str, Any]) -> AgentContext:
        c = self.db.conn()
        p = c.execute("SELECT idea_json FROM projects WHERE id=?", (job["project_id"],)).fetchone()
        idea = IdeaIn.model_validate_json(p["idea_json"])
        prior = {}
        for kind in STAGE_BY_NAME[job["stage"]].needs:
            a = c.execute("SELECT path FROM artifacts WHERE project_id=? AND kind=?", (job["project_id"], kind)).fetchone()
            if a is None:
                raise BlockedError(f"required input artifact '{kind}' is missing")
            prior[kind] = artifacts.read_json(a["path"])
        for kind in STAGE_BY_NAME[job["stage"]].optional:
            a = c.execute("SELECT path FROM artifacts WHERE project_id=? AND kind=?", (job["project_id"], kind)).fetchone()
            if a is not None:
                prior[kind] = artifacts.read_json(a["path"])
        q = c.execute(
            "SELECT answer FROM questions WHERE project_id=? AND status='ANSWERED' ORDER BY answered_at DESC LIMIT 1",
            (job["project_id"],),
        ).fetchone()
        ctx = AgentContext(job["project_id"], idea, self.settings, prior, q["answer"] if q else None)
        ctx.workspace = self.settings.home / "workspaces" / job["project_id"]
        ctx.workspace.mkdir(parents=True, exist_ok=True)
        ctx.approvals = {r["action"]: r["status"] for r in c.execute("SELECT action,status FROM approvals WHERE project_id=?", (job["project_id"],))}
        ctx.project_title = c.execute("SELECT title FROM projects WHERE id=?", (job["project_id"],)).fetchone()["title"]
        if self.settings.llm_provider in STAGE_BY_NAME[job["stage"]].handlers and self.settings.llm_provider != "heuristic":
            ctx.llm = self._llm_provider()
            self._budget_gate(job["project_id"])
        return ctx

    def _llm_provider(self):
        if self._llm is None:
            if self.settings.llm_provider != "anthropic":
                raise BlockedError(f"unknown LLM provider '{self.settings.llm_provider}'")
            self._llm = llm.AnthropicProvider(self.settings)
        return self._llm

    def _budget_gate(self, project_id: str) -> None:
        c = self.db.conn()
        if store.spend_since(c, month_start()) >= self.settings.monthly_budget_usd:
            raise BlockedError("monthly budget reached (FACTORY_MONTHLY_BUDGET_USD); paid calls paused")
        if store.spend_since(c, 0, project_id) >= self.settings.project_budget_usd:
            raise BlockedError("per-project budget reached (FACTORY_PROJECT_BUDGET_USD)")

    def handler_for(self, stage: str) -> Callable[[AgentContext], HandlerResult]:
        return STAGE_BY_NAME[stage].handlers[self.settings.llm_provider if self.settings.llm_provider in STAGE_BY_NAME[stage].handlers else "heuristic"]

    def heartbeat(self, job: dict[str, Any]) -> str:
        """'ok' | 'lost' (cancelled / superseded) | 'stop' (emergency stop; job released)."""
        with self.db.tx() as c:
            if store.get_setting(c, "emergency_stop") == "1" and jobs.owns(c, job):
                jobs.release(c, job)
                store.log_event(c, "warning", "worker", "Emergency stop: running job released back to the queue", job["project_id"], job["id"])
                self._recompute(c, job["project_id"])
                return "stop"
            return "ok" if jobs.heartbeat(c, job, self.settings.lease_seconds) else "lost"

    def complete_job(self, job: dict[str, Any], result: HandlerResult) -> bool:
        """Verify the artifact, then atomically: store it, mark success, queue the next stage."""
        stage = STAGE_BY_NAME[job["stage"]]
        out = result.output
        path, sha, nbytes = artifacts.write_json(self.settings, job["project_id"], stage.name, job["attempt"], out)
        problems = artifacts.verify(path, sha, STAGE_OUTPUT_MODELS[stage.name]) + stage.verify(out)
        if problems:
            raise VerificationError("; ".join(problems))
        now = time.time()
        with self.db.tx() as c:
            if not jobs.owns(c, job):
                store.log_event(c, "warning", "worker", "Discarded result from a stale or cancelled attempt", job["project_id"], job["id"])
                return False
            prev = c.execute("SELECT version FROM artifacts WHERE project_id=? AND kind=?", (job["project_id"], stage.name)).fetchone()
            c.execute(
                "INSERT INTO artifacts(id,project_id,job_id,kind,version,path,sha256,bytes,schema_name,proof_level,"
                "verified_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(project_id,kind) DO UPDATE SET "
                "job_id=excluded.job_id, version=artifacts.version+1, path=excluded.path, sha256=excluded.sha256, "
                "bytes=excluded.bytes, verified_at=excluded.verified_at, proof_level=excluded.proof_level",
                ("art_" + uuid.uuid4().hex[:10], job["project_id"], job["id"], stage.name, 1, str(path), sha, nbytes,
                 type(out).__name__, getattr(out, "proof_level", "Generated"), now, now),
            )
            u = result.usage
            store.record_cost(c, job["project_id"], job["id"], u.provider, u.model, u.tokens_in, u.tokens_out, u.usd, u.estimated)
            store.log_event(c, "info", stage.name, f"Artifact verified (sha256 {sha[:12]}, v{(prev['version'] + 1) if prev else 1}, method {out.generated_by.method})", job["project_id"], job["id"])
            fault = getattr(out, "fault_injected", None)
            if fault:
                store.log_event(c, "warning", stage.name, f"DEMO FAULT '{fault}' was injected at generation to exercise the repair loop", job["project_id"], job["id"])
            for r in getattr(out, "repair_rounds", []):
                store.log_event(c, "info", stage.name, f"Repair round {r.round}: {r.action}", job["project_id"], job["id"], {"failure": r.failure_summary})
            question = getattr(out, "blocking_question", None)
            escalation = getattr(out, "escalation", None)
            if escalation:
                jobs.block(c, job, "ESCALATED: " + escalation)
                store.log_event(c, "error", stage.name, "Escalated to the owner: " + escalation[:300], job["project_id"], job["id"])
            elif question:
                qid = "q_" + uuid.uuid4().hex[:8]
                c.execute("INSERT INTO questions(id,project_id,job_id,text,created_at) VALUES(?,?,?,?,?)", (qid, job["project_id"], job["id"], question, now))
                jobs.block(c, job, "awaiting owner answer to one clarifying question")
                store.log_event(c, "info", stage.name, "Needs one answer from the owner before continuing", job["project_id"], job["id"], {"question_id": qid})
            else:
                jobs.mark_success(c, job)
                self._after_success(c, job, stage.name, out, now)
                nxt = STAGE_BY_NAME.get(stage.next) if stage.next else None
                if nxt and nxt.built:
                    jobs.enqueue(c, job["project_id"], nxt.name, nxt.max_attempts, nxt.timeout_s)
                    store.log_event(c, "info", "coordinator", f"{nxt.title} stage queued", job["project_id"])
                elif nxt:
                    store.log_event(c, "info", "coordinator", f"Next stage '{nxt.title}' is not built yet (phase {nxt.phase}); pipeline waits here", job["project_id"])
            self._recompute(c, job["project_id"])
        return True

    def _after_success(self, c, job: dict[str, Any], stage: str, out, now: float) -> None:
        """Stage-specific records written in the same transaction as the success."""
        if stage == "github_release" and out.status == "PUBLISHED":
            # one publication per project+commit: a repeated completion cannot create a duplicate release record
            c.execute(
                "INSERT OR IGNORE INTO publications(id,project_id,kind,target,external_id,url,status,idempotency_key,detail_json,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("pub_" + uuid.uuid4().hex[:10], job["project_id"], "repo", out.target, out.repo_name, out.url, "PUBLISHED",
                 f"repo:{job['project_id']}:{out.commit_sha}", json.dumps({"visibility": out.visibility, "proof": out.proof_level}), now, now),
            )
            store.log_event(c, "info", stage, f"Release published to {out.target} and verified: {out.url}", job["project_id"], job["id"])
        elif stage == "github_release":
            store.log_event(c, "info", stage, "Release prepared locally; READY_TO_PUBLISH (nothing pushed)", job["project_id"], job["id"])
        elif stage == "reel":
            # one content item per rendered video (deterministic id): re-completing cannot queue the same reel twice
            c.execute(
                "INSERT OR IGNORE INTO content_items(id,project_id,platform,kind,status,title,caption,hashtags_json,media_path,media_sha256,"
                "package_sha256,campaign_ref,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (out.content_id, job["project_id"], "instagram", "reel", "READY_TO_PUBLISH", out.plan.scenes[0].narration[:100], out.plan.caption,
                 json.dumps(out.plan.hashtags), out.video_path, out.video_sha256, out.package_sha256, out.campaign_ref, now, now),
            )
            store.log_event(c, "info", stage, f"Reel passed QC and was queued as {out.content_id} (READY_TO_PUBLISH; voice is a stock fallback, not the owner's)", job["project_id"], job["id"])

    def fail_job(self, job: dict[str, Any], error: str, retryable: bool = True) -> str:
        with self.db.tx() as c:
            if not jobs.owns(c, job):
                return "stale"
            st = jobs.fail_attempt(c, job, error, self.settings.backoff_base, self.settings.backoff_cap, retryable)
            lvl = "error" if st == jobs.DEAD else "warning"
            store.log_event(c, lvl, job["stage"], f"Attempt {job['attempt']}/{job['max_attempts']} failed: {error[:300]} -> {st}", job["project_id"], job["id"])
            self._recompute(c, job["project_id"])
            return st

    def require_approval(self, job: dict[str, Any], action: str, summary: str) -> None:
        """Park the job until the owner decides. One approval row per project+action (idempotent)."""
        now = time.time()
        with self.db.tx() as c:
            if not jobs.owns(c, job):
                return
            c.execute(
                "INSERT INTO approvals(id,project_id,job_id,action,summary,requested_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(project_id,action) DO UPDATE SET job_id=excluded.job_id, summary=excluded.summary "
                "WHERE approvals.status='PENDING'",
                ("apr_" + uuid.uuid4().hex[:8], job["project_id"], job["id"], action, summary[:1500], now),
            )
            jobs.block(c, job, f"AWAITING APPROVAL: {action}")
            store.log_event(c, "warning", job["stage"], f"Approval needed from the owner: {action}", job["project_id"], job["id"], {"summary": summary[:500]})
            self._recompute(c, job["project_id"])

    def decide_approval(self, approval_id: str, approve: bool) -> bool:
        with self.db.tx() as c:
            a = c.execute("SELECT * FROM approvals WHERE id=? AND status='PENDING'", (approval_id,)).fetchone()
            if a is None:
                return False
            c.execute("UPDATE approvals SET status=?, decided_at=? WHERE id=?", ("APPROVED" if approve else "REJECTED", time.time(), approval_id))
            store.log_event(c, "warning", "owner", f"Owner {'approved' if approve else 'rejected'}: {a['action']}", a["project_id"], a["job_id"])
            content.apply_approval_decision(c, a["project_id"], a["action"], approve)
            if a["job_id"] and approve:
                c.execute("UPDATE jobs SET attempt=0 WHERE id=?", (a["job_id"],))
                jobs.unblock(c, a["job_id"])
            elif a["job_id"]:
                jobs.cancel(c, a["job_id"])
            self._recompute(c, a["project_id"])
            return True

    def list_approvals(self, status: str | None = None) -> list[dict[str, Any]]:
        c = self.db.conn()
        q = "SELECT a.*, p.title FROM approvals a JOIN projects p ON p.id=a.project_id"
        rows_ = c.execute(q + (" WHERE a.status=? ORDER BY a.requested_at DESC" if status else " ORDER BY a.requested_at DESC"), (status,) if status else ())
        return store.rows(rows_)

    def block_job(self, job: dict[str, Any], reason: str) -> None:
        with self.db.tx() as c:
            if not jobs.owns(c, job):
                return
            jobs.block(c, job, reason)
            store.log_event(c, "warning", job["stage"], f"BLOCKED: {reason}", job["project_id"], job["id"])
            self._recompute(c, job["project_id"])

    def recover(self) -> list[dict[str, Any]]:
        """Requeue (or dead-letter) jobs whose worker vanished. Safe to call repeatedly from any worker."""
        with self.db.tx() as c:
            reaped = jobs.reap_expired(c, self.settings.backoff_base, self.settings.backoff_cap)
            for j in reaped:
                store.log_event(c, "warning", "recovery", f"Recovered orphaned {j['stage']} job (attempt {j['attempt']}/{j['max_attempts']}) -> {j['new_status']}", j["project_id"], j["id"])
                self._recompute(c, j["project_id"])
        return reaped

    # ------------------------------------------------------------ owner controls

    def answer_question(self, project_id: str, question_id: str, answer: str) -> None:
        answer, _ = redact_text(answer.strip())
        with self.db.tx() as c:
            q = c.execute("SELECT * FROM questions WHERE id=? AND project_id=? AND status='OPEN'", (question_id, project_id)).fetchone()
            if q is None:
                raise KeyError("no such open question")
            c.execute("UPDATE questions SET status='ANSWERED', answer=?, answered_at=? WHERE id=?", (answer, time.time(), question_id))
            c.execute("UPDATE jobs SET attempt=0 WHERE id=?", (q["job_id"],))
            jobs.unblock(c, q["job_id"])
            store.log_event(c, "info", "owner", "Owner answered the clarifying question; requirements will be regenerated", project_id, q["job_id"])
            self._recompute(c, project_id)

    def set_project_paused(self, project_id: str, paused: bool) -> None:
        with self.db.tx() as c:
            c.execute("UPDATE projects SET paused=?, updated_at=? WHERE id=?", (int(paused), time.time(), project_id))
            store.log_event(c, "info", "owner", "Project paused" if paused else "Project resumed", project_id)

    def cancel_project(self, project_id: str) -> None:
        with self.db.tx() as c:
            c.execute("UPDATE projects SET cancelled=1, updated_at=? WHERE id=?", (time.time(), project_id))
            for j in store.rows(c.execute("SELECT id FROM jobs WHERE project_id=?", (project_id,))):
                jobs.cancel(c, j["id"])
            store.log_event(c, "warning", "owner", "Project cancelled", project_id)
            self._recompute(c, project_id)

    def cancel_job(self, job_id: str) -> bool:
        with self.db.tx() as c:
            j = jobs.get(c, job_id)
            ok = bool(j) and jobs.cancel(c, job_id)
            if ok:
                store.log_event(c, "warning", "owner", f"{j['stage']} job cancelled", j["project_id"], job_id)
                self._recompute(c, j["project_id"])
            return ok

    def retry_job(self, job_id: str) -> bool:
        with self.db.tx() as c:
            j = jobs.get(c, job_id)
            ok = bool(j) and jobs.retry(c, job_id)
            if ok:
                c.execute("UPDATE projects SET cancelled=0 WHERE id=?", (j["project_id"],))
                store.log_event(c, "info", "owner", f"{j['stage']} job retried manually", j["project_id"], job_id)
                self._recompute(c, j["project_id"])
            return ok

    def set_global(self, key: str, on: bool) -> None:
        """key: 'global_paused' | 'emergency_stop'."""
        with self.db.tx() as c:
            store.set_setting(c, key, "1" if on else "0")
            store.log_event(c, "warning", "owner", f"{key} = {on}")

    # ------------------------------------------------------------ derived state / views

    def _recompute(self, c, project_id: str) -> None:
        p = c.execute("SELECT cancelled FROM projects WHERE id=?", (project_id,)).fetchone()
        js = store.rows(c.execute("SELECT stage,status FROM jobs WHERE project_id=?", (project_id,)))
        st = {j["status"] for j in js}
        done = {j["stage"] for j in js if j["status"] == jobs.SUCCEEDED}
        if p["cancelled"]:
            status = "CANCELLED"
        elif jobs.BLOCKED in st:
            has_q = c.execute("SELECT 1 FROM questions WHERE project_id=? AND status='OPEN'", (project_id,)).fetchone()
            status = "NEEDS_INPUT" if has_q else "BLOCKED"
        elif jobs.DEAD in st:
            status = "FAILED"
        elif st & {jobs.QUEUED, jobs.RUNNING}:
            status = "RUNNING"
        elif js and all(j["status"] == jobs.SUCCEEDED for j in js) and self._chain_ended(done):
            status = "AWAITING_NEXT_STAGE"
        elif jobs.CANCELLED in st:
            status = "STOPPED"
        else:
            status = "RUNNING"
        c.execute("UPDATE projects SET status=?, updated_at=? WHERE id=?", (status, time.time(), project_id))

    @staticmethod
    def _chain_ended(done: set[str]) -> bool:
        """True when the last finished stage has no built stage after it (the pipeline waits at the build frontier)."""
        last = max((STAGE_BY_NAME[s] for s in done), key=lambda s: STAGES.index(s), default=None)
        if last is None:
            return False
        nxt = STAGE_BY_NAME.get(last.next) if last.next else None
        return nxt is None or not nxt.built

    def list_projects(self) -> list[dict[str, Any]]:
        c = self.db.conn()
        return store.rows(c.execute("SELECT id,title,status,priority,paused,cancelled,publishing_preference,created_at,updated_at FROM projects ORDER BY created_at DESC"))

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        c = self.db.conn()
        p = store.row(c.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone())
        if p is None:
            return None
        p["idea"] = json.loads(p.pop("idea_json"))
        js = {j["stage"]: j for j in store.rows(c.execute("SELECT * FROM jobs WHERE project_id=?", (project_id,)))}
        arts = store.rows(c.execute("SELECT id,kind,version,sha256,bytes,schema_name,proof_level,verified_at FROM artifacts WHERE project_id=? ORDER BY created_at", (project_id,)))
        art_kinds = {a["kind"] for a in arts}
        now = time.time()
        stages = []
        for s in STAGES:
            j = js.get(s.name)
            if s.synthetic:
                display = "SUCCEEDED" if s.name in art_kinds else "PENDING"
            elif s.embedded_in:
                host = js.get(s.embedded_in)
                rep = self._report_for(project_id, s.embedded_in) if host and host["status"] in (jobs.SUCCEEDED, jobs.BLOCKED) else None
                if rep is None:
                    display = "PENDING"
                elif host["status"] == jobs.BLOCKED:
                    display = "ESCALATED"
                else:
                    display = "SUCCEEDED" if rep.get("repair_rounds") else "NOT_NEEDED"
                j = None
            elif s.module:
                display = "MODULE"
            elif not s.built:
                display = "NOT_BUILT"
            elif j is None:
                display = "PENDING"
            elif j["status"] == jobs.QUEUED and j["attempt"] > 0 and j["run_after"] > now:
                display = "RETRY_WAIT"
            else:
                display = j["status"]
            stages.append({"name": s.name, "title": s.title, "phase": s.phase, "built": s.built, "display_status": display, "job": j})
        p["stages"] = stages
        p["artifacts"] = arts
        p["questions"] = store.rows(c.execute("SELECT id,text,status,answer FROM questions WHERE project_id=? ORDER BY created_at", (project_id,)))
        p["cost_usd"] = store.spend_since(c, 0, project_id)
        return p

    def _report_for(self, project_id: str, kind: str) -> dict[str, Any] | None:
        a = self.db.conn().execute("SELECT path FROM artifacts WHERE project_id=? AND kind=?", (project_id, kind)).fetchone()
        return artifacts.read_json(a["path"]) if a else None

    def package_path(self, project_id: str) -> Path | None:
        """The verified package zip, only if the documentation stage succeeded."""
        rep = self._report_for(project_id, "documentation")
        if rep and Path(rep["zip_path"]).is_file():
            return Path(rep["zip_path"])
        return None

    def artifact_content(self, project_id: str, artifact_id: str) -> dict[str, Any] | None:
        c = self.db.conn()
        a = c.execute("SELECT path FROM artifacts WHERE id=? AND project_id=?", (artifact_id, project_id)).fetchone()
        return artifacts.read_json(a["path"]) if a else None

    def overview(self) -> dict[str, Any]:
        c = self.db.conn()
        by_status = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM projects GROUP BY status")}
        total = sum(by_status.values())
        spend = store.spend_since(c, month_start())
        one = lambda q: c.execute(q).fetchone()[0] or 0  # noqa: E731
        money = lambda kind: one(f"SELECT SUM(amount_inr) FROM money WHERE kind='{kind}'")  # noqa: E731
        return {
            "projects": {
                "total": total,
                "in_progress": by_status.get("RUNNING", 0),
                "completed_built_stages": by_status.get("AWAITING_NEXT_STAGE", 0),
                "needs_input": by_status.get("NEEDS_INPUT", 0),
                "blocked": by_status.get("BLOCKED", 0),
                "failed": by_status.get("FAILED", 0),
                "by_status": by_status,
            },
            "jobs": jobs.counts(c),
            "failed_jobs": jobs.counts(c).get(jobs.DEAD, 0),
            "cost": {"month_usd": spend, "monthly_budget_usd": self.settings.monthly_budget_usd, "llm_provider": self.settings.llm_provider},
            "controls": {
                "global_paused": store.get_setting(c, "global_paused") == "1",
                "emergency_stop": store.get_setting(c, "emergency_stop") == "1",
            },
            "business": {  # observed counts and ledgers (rupees); booked and collected are separate
                "published_repos": one("SELECT COUNT(*) FROM publications WHERE kind='repo' AND status='PUBLISHED'"),
                "reels_generated": one("SELECT COUNT(*) FROM content_items"),
                "reels_published": one("SELECT COUNT(*) FROM content_items WHERE status='PUBLISHED'"),
                "active_leads": one("SELECT COUNT(*) FROM leads WHERE stage NOT IN ('WON','LOST')"),
                "pending_approvals": one("SELECT COUNT(*) FROM approvals WHERE status='PENDING'"),
                "booked_inr": money("booked"), "collected_inr": money("collected"),
                "costs_inr": money("cost") + money("support_cost"),
            },
        }

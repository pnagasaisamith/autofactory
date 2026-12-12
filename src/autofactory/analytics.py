"""Analytics (Module P) and proposal-only improvement suggestions (Module R).

Every number is computed from recorded data. Anything that cannot be computed is None ("unavailable"), never zero
and never an estimate presented as an observation. Suggestions are PROPOSALS: nothing here changes behaviour.
"""

from __future__ import annotations

import statistics
from typing import Any

from . import artifacts
from .db import Database
from .leads import LeadService


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 3) if den else None


def _reports(db: Database, kind: str) -> list[dict[str, Any]]:
    out = []
    for r in db.conn().execute("SELECT a.path, a.project_id, a.verified_at FROM artifacts a WHERE a.kind=?", (kind,)):
        try:
            d = artifacts.read_json(r["path"])
        except (OSError, ValueError):
            continue
        d["_project_id"], d["_at"] = r["project_id"], r["verified_at"]
        out.append(d)
    return out


def technical(db: Database) -> dict[str, Any]:
    c = db.conn()
    bt = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM jobs WHERE stage='build_test' GROUP BY status")}
    finished = bt.get("SUCCEEDED", 0) + bt.get("BLOCKED", 0) + bt.get("DEAD", 0)
    reports = _reports(db, "build_test")
    durations = []
    for r in c.execute("SELECT p.created_at c, a.verified_at v FROM projects p JOIN artifacts a ON a.project_id=p.id AND a.kind='documentation'"):
        durations.append(r["v"] - r["c"])
    done = c.execute("SELECT COUNT(DISTINCT project_id) n FROM artifacts WHERE kind='documentation'").fetchone()["n"]
    cost = c.execute("SELECT COALESCE(SUM(usd),0) s, COALESCE(MIN(estimated),0) e FROM cost_records WHERE project_id IN (SELECT project_id FROM artifacts WHERE kind='documentation')").fetchone()
    stage_fail = {}
    for r in c.execute("SELECT stage, SUM(status='DEAD') dead, COUNT(*) n FROM jobs GROUP BY stage"):
        stage_fail[r["stage"]] = {"dead": int(r["dead"] or 0), "jobs": r["n"], "failure_rate": _rate(int(r["dead"] or 0), r["n"])}
    rel = c.execute("SELECT SUM(status='PUBLISHED') ok FROM publications WHERE kind='repo'").fetchone()["ok"] or 0
    rel_jobs = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM jobs WHERE stage='github_release' GROUP BY status")}
    # mean time to recover: from a 'recovery' event to the job's eventual success
    mttr = []
    for r in c.execute("SELECT e.ts t, j.finished_at f FROM events e JOIN jobs j ON j.id=e.job_id WHERE e.source='recovery' AND j.status='SUCCEEDED' AND j.finished_at IS NOT NULL"):
        mttr.append(r["f"] - r["t"])
    return {
        "build_success_rate": _rate(bt.get("SUCCEEDED", 0), finished),
        "builds_finished": finished,
        "test_pass_rate": _rate(sum(1 for r in reports if r["status"] == "passed"), len(reports)),
        "repair_attempts_per_build": round(statistics.mean(len(r["repair_rounds"]) for r in reports), 2) if reports else None,
        "idea_to_working_seconds_median": round(statistics.median(durations), 1) if durations else None,
        "completed_projects": done,
        "cost_per_completed_project_usd": round(float(cost["s"]) / done, 4) if done else None,
        "cost_note": "all spend recorded so far is from the free offline heuristic path" if done and not cost["s"] else None,
        "release_success_rate": _rate(rel, rel + sum(rel_jobs.get(k, 0) for k in ("DEAD",))),
        "failure_rate_by_stage": stage_fail,
        "mean_time_to_recover_seconds": round(statistics.mean(mttr), 1) if mttr else None,
        "kind": "observed",
    }


def content(db: Database) -> dict[str, Any]:
    c = db.conn()
    by_status = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM content_items GROUP BY status")}
    obs = {}
    for r in c.execute("SELECT m.name, SUM(m.value) s, COUNT(m.value) n FROM metrics m WHERE m.source!='unavailable' AND m.value IS NOT NULL GROUP BY m.name"):
        obs[r["name"]] = {"total": r["s"], "samples": r["n"]}
    unavailable = [r["name"] for r in c.execute("SELECT DISTINCT name FROM metrics WHERE source='unavailable'")]
    return {"reels_by_status": by_status, "reels_generated": sum(by_status.values()) or None, "reels_published": by_status.get("PUBLISHED"),
            "observed_metrics": obs or None, "unavailable_metrics": unavailable or None,
            "attributable_enquiries": c.execute("SELECT COUNT(*) n FROM leads WHERE campaign_ref IS NOT NULL").fetchone()["n"] or None, "kind": "observed"}


def business(db: Database, leads: LeadService) -> dict[str, Any]:
    r = leads.revenue_report()
    support = leads._sum("support_cost")
    return {**r, "support_costs_inr": support, "kind": "observed (pipeline value is an estimate)"}


def suggestions(db: Database) -> list[dict[str, Any]]:
    """PROPOSAL_ONLY. Each carries its evidence; the owner decides. Nothing is applied automatically."""
    out = []
    repaired: dict[str, int] = {}
    reports = _reports(db, "build_test")
    for r in reports:
        for rr in r["repair_rounds"]:
            for f in rr["files_changed"]:
                repaired[f] = repaired.get(f, 0) + 1
    for f, n in sorted(repaired.items(), key=lambda x: -x[1]):
        if n >= 2:
            out.append({"kind": "template_review", "evidence": f"{f} needed repair in {n} of {len(reports)} builds", "proposal": f"Review the template source for {f}; the repair loop is masking a recurring generation fault.", "status": "PROPOSAL_ONLY"})
    for stage, d in technical(db)["failure_rate_by_stage"].items():
        if d["jobs"] >= 5 and d["failure_rate"] and d["failure_rate"] > 0.2:
            out.append({"kind": "stage_reliability", "evidence": f"{stage}: {d['dead']} of {d['jobs']} jobs dead-lettered", "proposal": f"Investigate why the {stage} stage fails; consider a different retry policy.", "status": "PROPOSAL_ONLY"})
    pub = db.conn().execute("SELECT COUNT(*) n FROM content_items WHERE status='PUBLISHED'").fetchone()["n"]
    if pub < 3:
        out.append({"kind": "insufficient_data", "evidence": f"{pub} reel(s) published", "proposal": "No content recommendation yet: at least 3 published reels with observed metrics are needed before comparing topics or CTAs.", "status": "PROPOSAL_ONLY"})
    else:
        best = db.conn().execute("SELECT c.campaign_ref, c.title, SUM(m.value) v FROM content_items c JOIN metrics m ON m.content_id=c.id WHERE m.name='views' AND m.source!='unavailable' GROUP BY c.id ORDER BY v DESC LIMIT 1").fetchone()
        if best and best["v"]:
            leads = db.conn().execute("SELECT COUNT(*) n FROM leads WHERE campaign_ref=?", (best["campaign_ref"],)).fetchone()["n"]
            out.append({"kind": "content", "evidence": f"'{best['title']}' has the most observed views ({int(best['v'])}) and {leads} attributed enquiries", "proposal": "Consider a follow-up on the same topic; judge by enquiries, not views alone.", "status": "PROPOSAL_ONLY"})
    return out


def report(db: Database, leads: LeadService) -> dict[str, Any]:
    return {"technical": technical(db), "content": content(db), "business": business(db, leads), "suggestions": suggestions(db),
            "note": "None means unavailable (not enough data), never zero. Suggestions are proposals only and change nothing."}

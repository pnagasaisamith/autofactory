"""Phases 3 to 7 end to end through a real server process.

Idea -> tested package -> quality gate -> approval -> push to a LOCAL git remote -> demo -> 1080x1920 reel (real Chrome,
Windows speech, ffmpeg) -> content approval -> publish to a MOCK Instagram Graph API -> lead through the public form ->
attribution back to the reel and project -> deal won -> booked/collected/costs -> analytics, health and a verified backup.

Nothing here talks to GitHub, Instagram or any paid service. Mocks are in-process stand-ins and are labelled as such.
Run:  .venv\\Scripts\\python.exe scripts\\acceptance_full.py     (about 2 minutes, cost $0)
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))

import acceptance_test as base  # noqa: E402
from acceptance_test import check, free_port, say, wait_for  # noqa: E402

from autofactory import ops  # noqa: E402
from autofactory.adapters.git import find_git  # noqa: E402
from helpers import MockGraph  # noqa: E402

IG_TOKEN = "IGQ" + "m" * 40  # fake


def main() -> None:
    base.OUT_NAME = "acceptance_full_run.txt"
    home = Path(tempfile.mkdtemp(prefix="factory-accept3-"))
    remote = home.parent / (home.name + "-remote")
    graph = MockGraph(IG_TOKEN)
    srv = base.Server(home, free_port(), {
        "FACTORY_DEMO_STAGE_DELAY": "0", "FACTORY_LEASE_SECONDS": "60", "FACTORY_RELEASE_REMOTE_DIR": str(remote),
        "FACTORY_IG_TOKEN": IG_TOKEN, "FACTORY_IG_USER_ID": MockGraph.IG, "FACTORY_IG_GRAPH_URL": graph.url,
        "FACTORY_PUBLIC_MEDIA_BASE_URL": "https://media.example.invalid/reels", "FACTORY_OWNER_CONTACT": "owner@example.invalid", "FACTORY_LICENSE_CONFIRMED": "1", "FACTORY_IG_POLL_INTERVAL": "0.2",
    })
    srv.start()
    say("server started. GitHub: local bare remote only. Instagram: MOCK Graph API. No paid service, no real account.")
    idea = {"title": "Dental clinic lead-enquiry automation (fictional)", "idea": "WhatsApp lead-enquiry automation for a fictional small dental clinic",
            "problem": "Enquiries that arrive after hours are answered late or never", "solution": "Validate each enquiry, classify it, draft a reply for human review",
            "target_customer": "Small dental clinic owner", "expected_features": ["Classify enquiry type and urgency", "Draft a reply for approval", "Detect duplicate submissions"],
            "publishing_preference": "public_open_source"}
    pid = srv.req("POST", "/api/projects", idea)["id"]
    say(f"idea submitted: {pid}")

    # --- Phase 3: gate and approval ---
    def pending():
        return [a for a in srv.get("/api/approvals?status=pending") if a["project_id"] == pid]

    apr = wait_for(lambda: (pending() or [None])[0], 300, "the release approval request")
    p = srv.get(f"/api/projects/{pid}")
    check(p["status"] == "BLOCKED" and apr["action"] == "publish_release", "pipeline stopped at the release gate and asked the owner: " + apr["summary"][:90] + "...")
    check(not remote.exists(), "nothing was pushed while waiting for approval")
    srv.req("POST", f"/api/approvals/{apr['id']}/approve")
    say("owner approved the release")

    # --- Phase 4 ---
    final = wait_for(lambda: (lambda q: q if q["status"] in ("AWAITING_NEXT_STAGE", "BLOCKED", "FAILED") else None)(srv.get(f"/api/projects/{pid}")), 400, "demo and reel stages")
    check(final["status"] == "AWAITING_NEXT_STAGE", "pipeline finished every built stage (status AWAITING_NEXT_STAGE)")

    def art(kind):
        a = next(a for a in final["artifacts"] if a["kind"] == kind)
        return srv.get(f"/api/projects/{pid}/artifacts/{a['id']}")

    rel = art("github_release")
    bare = next(remote.glob("*.git"))
    head = subprocess.run([find_git(), "--git-dir", str(bare), "rev-parse", "refs/heads/main"], capture_output=True, text=True).stdout.strip()
    check(rel["status"] == "PUBLISHED" and rel["target"] == "local_remote" and rel["verified"] and head == rel["commit_sha"], f"release pushed after approval and verified: remote head {head[:10]} == local commit (a LOCAL remote, not GitHub)")
    demo, reel = art("demo"), art("reel")
    check(all(c["status"] == "passed" for c in demo["checks"]) and demo["label"] == "local_demo_of_package", "demo captured from real output, labelled a local demo, tied to the package hash")
    pr = reel["probe"]
    check(reel["status"] == "READY_TO_PUBLISH" and (pr["width"], pr["height"]) == (1080, 1920) and pr["has_audio"] and pr["black_frames"] == 0, f"reel passed QC: {pr['width']}x{pr['height']} {pr['fps']} fps {pr['duration_s']}s mean {pr['mean_volume_db']} dB")
    check(reel["voice"]["is_owner_voice"] is False, "voice is labelled a stock fallback; the owner's voice is not configured and not used")

    # --- Phase 5 ---
    items = srv.get("/api/content")
    check(len(items) == 1 and items[0]["status"] == "READY_TO_PUBLISH", "reel is in the content queue as READY_TO_PUBLISH")
    cid = items[0]["id"]
    try:
        srv.req("POST", f"/api/content/{cid}/schedule", {"when": time.time()})
        check(False, "scheduling without approval must be refused")
    except urllib.error.HTTPError as e:
        check(e.code == 409, "scheduling before owner approval is refused (409)")
    aid = srv.req("POST", f"/api/content/{cid}/request-approval")["approval_id"]
    srv.req("POST", f"/api/approvals/{aid}/approve")
    srv.req("POST", f"/api/content/{cid}/schedule", {"when": time.time() - 1})
    res = srv.req("POST", "/api/content/run-due")
    it = srv.get("/api/content")[0]
    check(res == [[cid, "published"]] and it["status"] == "PUBLISHED" and len(graph.posts) == 1, f"approved reel published through the adapter (MOCK Graph API): {it['url']}")
    check(graph.containers["cont1"]["is_ai_generated"] == "true" and graph.containers["cont1"]["media_type"] == "REELS", "container created as REELS with the AI-generated disclosure")
    check(srv.req("POST", "/api/content/run-due") == [] and len(graph.posts) == 1, "running the scheduler again does not post twice")
    m = srv.req("POST", f"/api/content/{cid}/collect-metrics")
    check(m["views"] == 120.0 and m["saved"] is None, f"metrics: observed {{views: {m['views']}}}, unavailable metrics stay null (not zero)")

    # --- Phase 6 ---
    ref = it["campaign_ref"]
    lead = srv.req("POST", f"/lead/{ref}", {"name": "Priya Example", "contact": "priya@example.org", "consent": True, "business": "Example Physio", "problem": "We miss WhatsApp enquiries after 6pm", "requested_features": "classify and draft replies"})
    t = srv.get(f"/api/leads/{lead['id']}/trace")
    check(t["attributed"] and t["project"]["id"] == pid and t["content"]["id"] == cid and t["repo"]["status"] == "PUBLISHED", "enquiry traced: lead -> campaign -> reel -> project -> repo")
    a = srv.get(f"/api/leads/{lead['id']}/assist")
    check(a["status"].startswith("DRAFT_NOT_SENT") and "free trial" not in a["draft_reply"].lower(), "AI assist produced a draft reply that is never sent")
    lid = lead["id"]
    for st in ("qualified", "contacted", "discovery", "proposal"):
        srv.req("POST", f"/api/leads/{lid}/stage/{st}")
    prop = srv.req("POST", f"/api/leads/{lid}/proposal")
    check("NOT SET" in prop["scope"]["pricing"], "proposal draft built from real scope; price and dates are not set by the system")
    try:
        srv.req("POST", f"/api/leads/{lid}/stage/won")
        check(False, "winning without an approved priced proposal must be refused")
    except urllib.error.HTTPError as e:
        check(e.code == 409, "a deal cannot be WON before the owner prices and approves a proposal (409)")
    srv.req("POST", f"/api/proposals/{prop['id']}/price", {"price_inr": 30000})
    srv.req("POST", f"/api/proposals/{prop['id']}/approve")
    srv.req("POST", f"/api/proposals/{prop['id']}/mark-sent")
    srv.req("POST", f"/api/leads/{lid}/stage/won")
    srv.req("POST", "/api/money", {"kind": "booked", "amount_inr": 30000, "lead_id": lid})
    srv.req("POST", "/api/money", {"kind": "collected", "amount_inr": 12000, "lead_id": lid})
    srv.req("POST", "/api/money", {"kind": "cost", "amount_inr": 700, "project_id": pid, "note": "domain"})
    rev = srv.get("/api/revenue")
    check((rev["booked_inr"], rev["collected_inr"], rev["outstanding_inr"], rev["net_cash_inr"]) == (30000, 12000, 18000, 11300), f"revenue ledger: booked 30000, collected 12000, outstanding 18000, net cash 11300; pipeline is separate ({rev['pipeline_value_inr_ESTIMATE_not_revenue']})")

    # --- Phase 7 ---
    an = srv.get("/api/analytics")
    tech = an["technical"]
    check(tech["build_success_rate"] == 1.0 and tech["completed_projects"] == 1 and tech["cost_per_completed_project_usd"] == 0.0, "analytics from real data: build success 1.0, 1 completed project, cost 0.0 USD")
    check(an["business"]["booked_inr"] == 30000 and an["content"]["reels_published"] == 1 and an["suggestions"][0]["status"] == "PROPOSAL_ONLY", "analytics: business and content figures observed; suggestions are proposals only")
    h = srv.get("/api/health/detail")
    check(h["ok"] and h["jobs"].get("DEAD", 0) == 0, f"health: database integrity ok, no dead-lettered jobs, flags: {h['flags'] or 'none'}")
    b = srv.req("POST", "/api/backup")
    check(not ops.integrity(home / "backups" / b["file"]), f"online backup taken while running and verified ({b['bytes']} bytes)")
    srv.kill()
    graph.stop()
    say("PHASES 3 TO 7 END-TO-END ACCEPTANCE PASSED")
    base.save()


if __name__ == "__main__":
    import urllib.error  # noqa: F401  (used for HTTPError above)

    main()

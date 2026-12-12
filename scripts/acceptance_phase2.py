"""Phase 2 acceptance: one example automation is generated, tested in isolation, and packaged with useful docs.

Runs the whole pipeline in a real server process with the demo fault switch on, so the report shows the tests
catching a real bug and the repair loop fixing it. Then verifies the downloaded package independently:
unzip into a fresh folder and run its tests and demo with a plain interpreter (not the factory's sandbox).

Run:  .venv\\Scripts\\python.exe scripts\\acceptance_phase2.py     (about 1 to 2 minutes, cost $0)
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

import acceptance_test as base
from acceptance_test import check, free_port, say, wait_for


def main() -> None:
    base.OUT_NAME = "acceptance_phase2_run.txt"
    home = Path(tempfile.mkdtemp(prefix="factory-accept2-"))
    srv = base.Server(home, free_port(), {"FACTORY_DEMO_STAGE_DELAY": "0", "FACTORY_DEMO_INJECT_FAULT": "classify_urgency_inverted", "FACTORY_LEASE_SECONDS": "30"})
    srv.start()
    say("server started with the demo fault switch ON (classify_urgency_inverted); no paid service involved")
    idea = {
        "title": "Dental clinic lead-enquiry automation (fictional)",
        "idea": "WhatsApp lead-enquiry automation for a fictional small dental clinic",
        "problem": "Enquiries that arrive after hours are answered late or never",
        "solution": "Validate each enquiry, classify it, draft a reply for human review, and return a structured result",
        "target_customer": "Small dental clinic owner",
        "expected_features": ["Classify enquiry type and urgency", "Draft a reply for approval", "Detect duplicate submissions"],
    }
    pid = srv.req("POST", "/api/projects", idea)["id"]
    say(f"idea submitted: {pid}")
    t0 = time.time()
    final = wait_for(lambda: (lambda p: p if p["status"] in ("AWAITING_NEXT_STAGE", "BLOCKED", "FAILED") else None)(srv.get(f"/api/projects/{pid}")), 600, "pipeline to finish")
    say(f"pipeline finished in {time.time() - t0:.0f}s with status {final['status']}")
    check(final["status"] == "AWAITING_NEXT_STAGE", "project reached AWAITING_NEXT_STAGE (everything built has succeeded)")
    st = {s["name"]: s["display_status"] for s in final["stages"]}
    check(all(st[n] == "SUCCEEDED" for n in ("requirements", "research_prd", "design", "generation", "build_test", "self_repair", "documentation")), "design, generation, build/test, self-repair, documentation all SUCCEEDED")

    def art(kind):
        a = next(a for a in final["artifacts"] if a["kind"] == kind)
        return srv.get(f"/api/projects/{pid}/artifacts/{a['id']}"), a

    rep, rep_meta = art("build_test")
    check(rep["status"] == "passed" and rep["proof_level"] == "Tested locally" and rep_meta["proof_level"] == "Tested locally", f"test report: passed, strongest proven status 'Tested locally' ({rep['tests_run']} tests)")
    check(rep["fault_injected"] == "classify_urgency_inverted" and len(rep["repair_rounds"]) == 1, "the injected bug was caught by the tests and repaired in 1 round: " + rep["repair_rounds"][0]["action"])
    check(rep["sandbox"]["mechanism"] == "windows-job-object" and rep["sandbox"]["env"] == "scrubbed", "tests ran in the sandbox (job object limits, scrubbed env); network NOT restricted is recorded")
    check([c["status"] for c in rep["acceptance"] if c["criterion_id"] == "AC5"] == ["blocked"], "unmet criterion AC5 (WhatsApp webhook) is reported blocked, not hidden")

    req = urllib.request.Request(f"http://127.0.0.1:{srv.port}/api/projects/{pid}/package", headers={"X-Factory-Token": srv.token()})
    out = Path(tempfile.mkdtemp(prefix="pkg-verify-"))
    zpath = out / "package.zip"
    zpath.write_bytes(urllib.request.urlopen(req, timeout=30).read())
    zipfile.ZipFile(zpath).extractall(out / "pkg")
    check((out / "pkg" / "README.md").is_file(), f"package downloaded through the API and unzipped ({len(list((out / 'pkg').rglob('*')))} entries)")
    r = subprocess.run([sys.executable, "-E", "-B", "-m", "unittest", "discover", "-s", "tests", "-t", "."], cwd=out / "pkg", capture_output=True, text=True)
    check(r.returncode == 0, "INDEPENDENT check: the unzipped package's own tests pass with a plain interpreter: " + r.stderr.strip().splitlines()[-3].strip())
    r = subprocess.run([sys.executable, "-E", "-B", "demo.py"], cwd=out / "pkg", capture_output=True, text=True)
    check(r.returncode == 0 and "emergency" in r.stdout and "high" in r.stdout, "INDEPENDENT check: demo.py runs; the emergency enquiry is urgency=high (the bug is really gone)")
    ex = json.loads((out / "pkg" / "examples" / "response.json").read_text())
    check(ex["sent"] is False and ex["draft_reply"]["requires_human_approval"], "example response is real output; nothing is ever sent")
    readme = (out / "pkg" / "README.md").read_text()
    check("tested locally" in readme.lower() and "not implemented" in readme.lower() and "mermaid" in (out / "pkg" / "docs" / "ARCHITECTURE.md").read_text(), "README states proven status and unbuilt integrations; architecture diagram present")
    srv.kill()
    say("PHASE 2 ACCEPTANCE PASSED")
    base.save()


if __name__ == "__main__":
    main()

"""Phase 1 acceptance test, against a real server process.

  1. Start the server, submit an idea over HTTP.
  2. Watch a job run (wait until it is RUNNING and visibly in progress).
  3. Hard-kill the server mid-job (no graceful shutdown: same as a crash or power loss).
  4. Restart it on the same data directory.
  5. Verify the project and its history survived, the orphaned job was recovered and re-run, the pipeline
     finished with verified artifacts, and nothing was duplicated.

Run:  .venv\\Scripts\\python.exe scripts\\acceptance_test.py
Writes its transcript to docs/acceptance_run.txt. Uses a temp data dir; touches nothing else. Cost: $0.
"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG: list[str] = []
OUT_NAME = "acceptance_run.txt"


def say(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    LOG.append(line)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, home: Path, port: int, overrides: dict | None = None):
        self.home, self.port, self.proc = home, port, None
        self.env = {
            **os.environ,
            "FACTORY_HOME": str(home),
            "FACTORY_PORT": str(port),
            "FACTORY_LEASE_SECONDS": "3",
            "FACTORY_POLL_INTERVAL": "0.2",
            "FACTORY_BACKOFF_BASE": "0",
            "FACTORY_DEMO_STAGE_DELAY": "4",  # simulated slow work so there is time to kill the server mid-job
            "FACTORY_LLM_PROVIDER": "heuristic",
            **(overrides or {}),
        }

    def start(self) -> None:
        self.proc = subprocess.Popen([sys.executable, "-m", "autofactory", "serve"], env=self.env, cwd=ROOT,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                if self.get("/api/health", auth=False)["ok"]:
                    return
            except Exception:  # noqa: BLE001
                time.sleep(0.2)
        raise SystemExit("FAIL: server did not start")

    def kill(self) -> None:
        # /T kills the whole tree: the venv python.exe is a launcher whose child is the real server, and killing
        # only the launcher would leave the server running (and the "restart" would not be a restart).
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True)
        self.proc.wait(10)

    def token(self) -> str:
        return (self.home / "admin_token").read_text().strip()

    def req(self, method: str, path: str, body=None, auth=True):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method,
                                   headers={"Content-Type": "application/json", **({"X-Factory-Token": self.token()} if auth else {})})
        with urllib.request.urlopen(r, timeout=10) as resp:
            return json.loads(resp.read())

    def get(self, path, auth=True):
        return self.req("GET", path, auth=auth)


def check(cond: bool, msg: str) -> None:
    say(("PASS  " if cond else "FAIL  ") + msg)
    if not cond:
        save()
        raise SystemExit(1)


def save() -> None:
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / OUT_NAME).write_text("\n".join(LOG) + "\n", encoding="utf-8")


def wait_for(fn, timeout: float, what: str):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.25)
    check(False, f"timed out waiting for {what}")


def main() -> None:
    home = Path(tempfile.mkdtemp(prefix="factory-accept-"))
    port = free_port()
    say(f"temp data dir: {home.name}  port: {port}  (lease 3s, simulated 5s of work per stage)")
    srv = Server(home, port)

    # 1. submit
    srv.start()
    say("server 1 started")
    idea = {
        "idea": "A voice agent that phones suppliers to chase unpaid invoices",
        "problem": "Chasing late invoices by hand takes hours each week",
        "solution": "Call the supplier contact, log the outcome, and draft a follow-up for review",
        "target_customer": "Small business owner",
        "expected_features": ["Log call outcomes", "Draft follow-up"],
    }
    proj = srv.req("POST", "/api/projects", idea)
    pid = proj["id"]
    check(pid.startswith("prj_") and proj["status"] == "RUNNING", f"idea accepted, project record created: {pid}")

    # 2. watch a job run
    def req_job():
        p = srv.get(f"/api/projects/{pid}")
        st = next(s for s in p["stages"] if s["name"] == "requirements")
        return st["job"] if st["job"] and st["job"]["status"] == "RUNNING" else None

    job = wait_for(req_job, 20, "requirements job to be RUNNING")
    check(job["attempt"] == 1, f"job {job['id']} is RUNNING (attempt 1), visible via the status API")
    before_events = srv.get(f"/api/projects/{pid}/events")
    check(any("Started attempt 1" in e["message"] for e in before_events), f"event log shows the start ({len(before_events)} events so far)")
    intake_sha = next(a["sha256"] for a in srv.get(f"/api/projects/{pid}")["artifacts"] if a["kind"] == "intake")

    # 3. hard kill mid-job
    srv.kill()
    say("server 1 KILLED mid-job (hard kill, no shutdown hooks)")
    db = sqlite3.connect(home / "factory.db")
    row = db.execute("select status, attempt from jobs where project_id=? and stage='requirements'", (pid,)).fetchone()
    check(row == ("RUNNING", 1), "on disk the job is still marked RUNNING attempt 1: orphaned, as a crash would leave it")
    check(db.execute("select count(*) from projects where id=?", (pid,)).fetchone()[0] == 1, "project record is on disk")
    db.close()

    # 4. restart on the same data dir
    srv.start()
    say("server 2 started on the same data directory")
    p = srv.get(f"/api/projects/{pid}")
    check(p["id"] == pid and p["idea"]["idea"] == idea["idea"], "project and its intake survived the restart")
    after_events = srv.get(f"/api/projects/{pid}/events")
    check(all(any(a["id"] == b["id"] for a in after_events) for b in before_events), "all pre-restart events are still in the log")

    # 5. recovery and completion
    final = wait_for(lambda: (lambda q: q if q["status"] in ("AWAITING_NEXT_STAGE", "BLOCKED") else None)(srv.get(f"/api/projects/{pid}")), 60, "pipeline to finish after recovery")
    events = srv.get(f"/api/projects/{pid}/events")
    check(any(e["source"] == "recovery" for e in events), "recovery event logged: " + next(e["message"] for e in events if e["source"] == "recovery"))
    req_stage = next(s for s in final["stages"] if s["name"] == "requirements")["job"]
    check(req_stage["status"] == "SUCCEEDED" and req_stage["attempt"] == 2, "requirements job re-ran as attempt 2 and SUCCEEDED")
    check(next(s for s in final["stages"] if s["name"] == "research_prd")["display_status"] == "SUCCEEDED", "next stage (product brief) ran and SUCCEEDED")
    check(next(s for s in final["stages"] if s["name"] == "design")["display_status"] == "BLOCKED", "design stage is honestly BLOCKED (no template for a voice-agent idea), not faked")
    kinds = sorted(a["kind"] for a in final["artifacts"])
    check(kinds == ["intake", "requirements", "research_prd"], f"verified artifacts present: {kinds}")
    check(next(a["sha256"] for a in final["artifacts"] if a["kind"] == "intake") == intake_sha, "intake artifact unchanged by the crash")
    spec = srv.get(f"/api/projects/{pid}/artifacts/{next(a['id'] for a in final['artifacts'] if a['kind'] == 'requirements')}")
    check(spec["generated_by"]["method"] == "heuristic" and spec["assumptions"], "requirements artifact is labelled heuristic and separates assumptions")
    db = sqlite3.connect(home / "factory.db")
    njobs = db.execute("select count(*) from jobs where project_id=?", (pid,)).fetchone()[0]
    nart = db.execute("select count(*) from artifacts where project_id=?", (pid,)).fetchone()[0]
    db.close()
    check(njobs == 3 and nart == 3, f"no duplicates after recovery: {njobs} jobs (one per stage), {nart} artifact rows")
    ui = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10).read().decode()
    check("Automation Factory" in ui, "control-centre UI is served")
    srv.kill()
    say("ACCEPTANCE TEST PASSED")
    save()


if __name__ == "__main__":
    main()

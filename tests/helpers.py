"""Shared test helpers: a fast stand-in for the sandboxed check suite, a mock GitHub API, a pipeline runner."""

from __future__ import annotations

import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from autofactory.adapters.git import find_git
from autofactory.config import Settings
from autofactory.db import Database
from autofactory.models import CheckResult, IdeaIn
from autofactory.pipeline import Coordinator
from autofactory.worker import Worker

DENTAL = IdeaIn(
    idea="WhatsApp lead-enquiry automation for a fictional dental clinic",
    problem="After-hours enquiries are missed",
    solution="Validate the enquiry, classify it, and draft a reply for human review",
    target_customer="Small dental clinic owner",
    expected_features=["Classify enquiry type", "Draft reply"],
)


def fake_run_checks(pkg, ws):
    """Stands in for the ~10 s sandboxed suite in tests that are about what happens AFTER testing."""
    names = ("syntax", "lint", "unit_tests", "static_safety_scan", "dependency_check", "secret_scan", "smoke_demo")
    return {
        "checks": [CheckResult(name=n, status="passed", detail="fake (test seam)") for n in names] + [CheckResult(name="type_check", status="not_run", detail="")],
        "ran": 41,
        "failing": [],
        "per_module": {"tests.test_service": (9, 0), "tests.test_validation": (12, 0), "tests.test_server": (10, 0), "tests.test_logging": (2, 0), "tests.test_classify": (8, 0)},
        "limits": {"mechanism": "fake", "env": "scrubbed", "network": "NOT restricted"},
    }


def make_env(tmp_path, **kw):
    kw.setdefault("backoff_base", 0.0)
    kw.setdefault("backoff_cap", 0.0)
    s = Settings.from_env(home=tmp_path / "data", **kw)
    db = Database(s.db_path)
    coord = Coordinator(db, s)
    return s, db, coord, Worker(db, s, coord)


def drain(worker, limit=40):
    n = 0
    while n < limit and worker.run_once():
        n += 1
    return n


def run_until(coord, worker, pid, stage, limit=40):
    """Run jobs until `stage` has succeeded (or nothing is runnable)."""
    for _ in range(limit):
        p = coord.get_project(pid)
        if next(s for s in p["stages"] if s["name"] == stage)["display_status"] == "SUCCEEDED":
            return p
        if not worker.run_once():
            break
    return coord.get_project(pid)


def stage(project, name):
    return next(s for s in project["stages"] if s["name"] == name)


def content(coord, pid, kind):
    p = coord.get_project(pid)
    return coord.artifact_content(pid, next(a["id"] for a in p["artifacts"] if a["kind"] == kind))


class MockGraph:
    """Just enough of the Instagram Graph API for the publisher. Counts every call so tests can prove no duplicates."""

    IG = "17841400000000000"

    def __init__(self, token: str):
        self.token = token
        self.containers: dict[str, dict] = {}
        self.posts: list[dict] = []
        self.requests: list[tuple[str, str]] = []  # (method, path incl. query)
        self.progress_polls = 1  # IN_PROGRESS answers before FINISHED
        self._polls: dict[str, int] = {}
        self.fail_publish_times = 0
        self.fail_permalink_times = 0
        self.quota_usage = 0
        self.metric_values = {"views": 120, "reach": 80, "likes": 7}
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _params(self):
                from urllib.parse import parse_qs, urlparse

                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                if self.command == "POST":
                    q.update({k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()).items()})
                return u.path.removeprefix("/v1"), q

            def _authed(self, q) -> bool:
                tok = q.get("access_token") or self.headers.get("Authorization", "").removeprefix("Bearer ")
                if tok != outer.token:
                    self._json(401, {"error": {"message": "Invalid OAuth access token.", "code": 190}})
                    return False
                return True

            def do_GET(self):  # noqa: N802
                path, q = self._params()
                outer.requests.append(("GET", self.path))
                if not self._authed(q):
                    return
                if path == f"/{outer.IG}/content_publishing_limit":
                    return self._json(200, {"data": [{"quota_usage": outer.quota_usage, "config": {"quota_total": 100}}]})
                if path == f"/{outer.IG}/media":
                    return self._json(200, {"data": [{"id": p["id"], "caption": p["caption"], "permalink": p["permalink"]} for p in reversed(outer.posts)]})
                parts = path.strip("/").split("/")
                if len(parts) == 2 and parts[1] == "insights":
                    m = q.get("metric")
                    if m in outer.metric_values:
                        return self._json(200, {"data": [{"name": m, "values": [{"value": outer.metric_values[m]}]}]})
                    return self._json(400, {"error": {"message": f"metric {m} not available", "code": 100}})
                cid = parts[0]
                if cid in outer.containers:
                    outer._polls[cid] = outer._polls.get(cid, 0) + 1
                    done = outer._polls[cid] > outer.progress_polls
                    return self._json(200, {"status_code": "FINISHED" if done else "IN_PROGRESS", "id": cid})
                for p in outer.posts:
                    if p["id"] == cid:
                        if outer.fail_permalink_times > 0:
                            outer.fail_permalink_times -= 1
                            return self._json(500, {"error": {"message": "temporary"}})
                        return self._json(200, {"permalink": p["permalink"], "id": cid})
                self._json(404, {"error": {"message": "unknown id"}})

            def do_POST(self):  # noqa: N802
                path, q = self._params()
                outer.requests.append(("POST", self.path))
                if not self._authed(q):
                    return
                if path == f"/{outer.IG}/media":
                    cid = f"cont{len(outer.containers) + 1}"
                    outer.containers[cid] = q
                    return self._json(200, {"id": cid})
                if path == f"/{outer.IG}/media_publish":
                    if outer.fail_publish_times > 0:
                        outer.fail_publish_times -= 1
                        return self._json(500, {"error": {"message": "temporary"}})
                    c = outer.containers[q["creation_id"]]
                    pid = f"media{len(outer.posts) + 1}"
                    outer.posts.append({"id": pid, "caption": c["caption"], "permalink": f"https://instagram.example/reel/{pid}/"})
                    return self._json(200, {"id": pid})
                self._json(404, {"error": {"message": "no such endpoint"}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class MockGitHub:
    """Just enough of the GitHub REST API for the release adapter. Repos are real bare git repos on disk."""

    def __init__(self, base: Path, token: str, owner: str):
        self.base, self.token, self.owner, self.calls = base, token, owner, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _auth(self) -> bool:
                if self.headers.get("Authorization") != f"Bearer {outer.token}":
                    self._json(401, {"message": "Bad credentials"})
                    return False
                return True

            def do_GET(self):  # noqa: N802
                outer.calls.append(("GET", self.path))
                if not self._auth():
                    return
                parts = self.path.strip("/").split("/")  # repos/<o>/<n>[/commits/main]
                bare = outer.base / parts[1] / f"{parts[2]}.git"
                if not bare.exists():
                    return self._json(404, {"message": "Not Found"})
                if len(parts) == 3:
                    return self._json(200, {"html_url": f"https://github.example/{parts[1]}/{parts[2]}", "private": False})
                r = subprocess.run([find_git(), "--git-dir", str(bare), "rev-parse", "--verify", "refs/heads/main"], capture_output=True, text=True)
                if r.returncode != 0:
                    return self._json(409, {"message": "Git Repository is empty."})
                self._json(200, {"sha": r.stdout.strip()})

            def do_POST(self):  # noqa: N802
                outer.calls.append(("POST", self.path))
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if not self._auth():
                    return
                bare = outer.base / outer.owner / f"{body['name']}.git"
                if bare.exists():
                    return self._json(422, {"message": "name already exists"})
                bare.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run([find_git(), "init", "--bare", "-b", "main", str(bare)], capture_output=True, check=True)
                self._json(201, {"html_url": f"https://github.example/{outer.owner}/{body['name']}", "private": body.get("private", False)})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def api_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    @property
    def git_base(self) -> str:
        return self.base.as_uri()

    def head(self, name: str) -> str | None:
        r = subprocess.run([find_git(), "--git-dir", str(self.base / self.owner / f"{name}.git"), "rev-parse", "--verify", "refs/heads/main"], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

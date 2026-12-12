"""Local git helpers and the two publishers: GitHub (REST + git push) and a local bare remote.

GitHubPublisher
  Config:   FACTORY_GITHUB_TOKEN (fine-grained token limited to the one owner/account; needs repository
            administration (create) and contents (write)), FACTORY_GITHUB_OWNER. Optional: FACTORY_GITHUB_API_URL,
            FACTORY_GITHUB_GIT_BASE (used to point tests at a mock).
  Ops:      create repo, push main, verify (repo exists, html_url, main head sha equals the local commit).
  Safety:   never overwrites an existing repo that has different history; token is passed to git through environment
            config, never in argv, URLs, logs or artifacts.
  Limits:   GitHub REST rate limits apply (a 403 with x-ratelimit-remaining 0 is retried later by the job queue).
  Cost:     free for public and private repos on a free account (verify current GitHub terms).
  Testing:  TESTED AGAINST A MOCK GitHub API plus real git against a local bare repo. NEVER RUN AGAINST GITHUB.COM.

LocalRemotePublisher
  Config:   FACTORY_RELEASE_REMOTE_DIR. Pushes to <dir>/<name>.git (real git). Not a public release.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from ..agents import BlockedError, PermanentError
from ..config import Settings

IDENT = ["-c", "user.name=Automation Factory", "-c", "user.email=factory@localhost.invalid", "-c", "core.autocrlf=false"]
CI_WORKFLOW = """name: ci
on: [push, pull_request]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: python -m unittest discover -s tests -t . -v
      - run: python demo.py
"""
GITIGNORE = "__pycache__/\n*.pyc\n.env\n.venv/\n.sandbox_tmp/\n.stdout.txt\n.stderr.txt\n"


@dataclass
class PublishResult:
    url: str
    sha: str
    verified: bool
    target: str
    created: bool


def _candidates() -> list[str]:
    out = [os.environ.get("FACTORY_GIT", ""), shutil.which("git") or ""]
    desktop = Path(os.environ.get("LOCALAPPDATA", "")) / "GitHubDesktop"
    out += [str(p) for p in sorted(desktop.glob("app-*/resources/app/git/cmd/git.exe"), reverse=True)]
    seen, uniq = set(), []
    for c in out:
        if c and c not in seen:
            seen.add(c)
            uniq.append(c)
    return uniq


def _push_roundtrip_works(exe: str) -> bool:
    """A git that can init and commit is not enough: some Windows builds crash in receive-pack/upload-pack."""
    import tempfile

    ident = ["-c", "user.name=probe", "-c", "user.email=probe@localhost.invalid"]
    with tempfile.TemporaryDirectory() as d:
        repo, bare = Path(d) / "r", Path(d) / "b.git"
        try:
            for args, cwd in ((["init", "-q", "-b", "main", str(repo)], None), (["init", "-q", "--bare", "-b", "main", str(bare)], None)):
                if subprocess.run([exe, *args], cwd=cwd, capture_output=True, timeout=60).returncode:
                    return False
            (repo / "p.txt").write_text("p")
            for args in (["add", "-A"], [*ident, "commit", "-q", "-m", "p"], ["push", "-q", str(bare), "HEAD:refs/heads/main"]):
                if subprocess.run([exe, *args], cwd=repo, capture_output=True, timeout=60).returncode:
                    return False
            return True
        except (OSError, subprocess.TimeoutExpired):
            return False
        finally:
            for p in (repo, bare):
                if p.exists():
                    rmtree_force(p)


_GIT: list[str | None] = []  # cache: [] = not probed yet


def find_git() -> str | None:
    """First git on this machine that can really push. Returns None if none can."""
    if not _GIT:
        _GIT.append(next((c for c in _candidates() if _push_roundtrip_works(c)), None))
    return _GIT[0]


def git(*args: str, cwd: Path | None = None, env: dict | None = None, timeout: int = 120) -> str:
    exe = find_git()
    if exe is None:
        raise BlockedError("no working git found: every installed git crashes on push (see docs/STATUS.md); install or repair Git for Windows")
    full_env = {**os.environ, **(env or {}), "GIT_TERMINAL_PROMPT": "0"}
    r = subprocess.run([exe, *IDENT, *args], cwd=cwd, env=full_env, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout.strip()


def rmtree_force(path: Path) -> None:
    """rmtree that also removes git's read-only object files on Windows."""

    def onerror(func, p, exc_info):
        os.chmod(p, 0o700)
        func(p)

    shutil.rmtree(path, onerror=onerror)


def prepare_repo(package_dir: Path, repo_dir: Path, message: str, tag: str, commit_epoch: int = 1_767_225_600) -> str:
    """Fresh local repo from the verified package files + CI workflow. Returns the commit sha.

    Deterministic: same files + message + commit_epoch give the same commit sha, so re-preparing after a crash yields
    the commit that may already be on the remote, and publishing again is a no-op instead of a 'different history' error."""
    if repo_dir.exists():
        rmtree_force(repo_dir)
    repo_dir.mkdir(parents=True)
    for f in sorted(package_dir.rglob("*")):
        if f.is_file() and not (set(f.relative_to(package_dir).parts) & {"__pycache__", ".sandbox_tmp"}) and not f.name.startswith(".std"):
            dest = repo_dir / f.relative_to(package_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, dest)
    (repo_dir / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
    wf = repo_dir / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text(CI_WORKFLOW, encoding="utf-8")
    git("init", "-b", "main", cwd=repo_dir)
    git("add", "-A", cwd=repo_dir)
    stamp = f"{commit_epoch} +0000"
    git("commit", "-m", message, cwd=repo_dir, env={"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})
    git("tag", tag, cwd=repo_dir)
    return git("rev-parse", "HEAD", cwd=repo_dir)


class LocalRemotePublisher:
    name = "local_remote"

    def __init__(self, settings: Settings):
        self.root = Path(settings.release_remote_dir) if settings.release_remote_dir else None

    def configured(self) -> bool:
        return self.root is not None

    def publish(self, repo_dir: Path, name: str, private: bool, description: str) -> PublishResult:
        bare = self.root / f"{name}.git"
        local = git("rev-parse", "HEAD", cwd=repo_dir)
        created = not bare.exists()
        if created:
            bare.parent.mkdir(parents=True, exist_ok=True)
            git("init", "--bare", "-b", "main", str(bare))
        head = _remote_head(bare)
        if head and head != local:
            raise PermanentError("remote already has different history; refusing to overwrite")
        if head != local:
            git("push", str(bare), "HEAD:refs/heads/main", cwd=repo_dir)
        verified = _remote_head(bare) == local
        return PublishResult(bare.as_uri(), local, verified, self.name, created)


def _remote_head(bare: Path) -> str | None:
    try:
        return git("--git-dir", str(bare), "rev-parse", "--verify", "refs/heads/main")
    except RuntimeError:
        return None


class GitHubPublisher:
    name = "github"

    def __init__(self, settings: Settings):
        self.s = settings

    def configured(self) -> bool:
        return bool(self.s.github_token and self.s.github_owner)

    def _api(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        req = urllib.request.Request(
            self.s.github_api_url.rstrip("/") + path,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={"Authorization": f"Bearer {self.s.github_token}", "Accept": "application/vnd.github+json", "Content-Type": "application/json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "automation-factory"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            data = {}
            try:
                data = json.loads(e.read() or b"{}")
            except ValueError:
                pass
            if e.code in (401, 403) and e.headers.get("x-ratelimit-remaining") != "0":
                raise BlockedError(f"GitHub rejected the credential ({e.code}): check token scope and expiry") from None
            if e.code in (404, 409, 422):
                return e.code, data
            raise RuntimeError(f"GitHub API {e.code}") from None  # 5xx / rate limit: retryable

    def publish(self, repo_dir: Path, name: str, private: bool, description: str) -> PublishResult:
        owner = self.s.github_owner
        local = git("rev-parse", "HEAD", cwd=repo_dir)
        status, repo = self._api("GET", f"/repos/{owner}/{name}")
        created = False
        if status == 404:
            status, repo = self._api("POST", "/user/repos", {"name": name, "private": private, "description": description[:300], "has_issues": True, "has_wiki": False})
            if status not in (200, 201):
                raise RuntimeError(f"could not create repository (HTTP {status})")
            created = True
        head_status, head = self._api("GET", f"/repos/{owner}/{name}/commits/main")
        remote_sha = head.get("sha") if head_status == 200 else None
        if remote_sha and remote_sha != local:
            raise PermanentError("repository already has different history; refusing to overwrite it")
        if remote_sha != local:
            token = base64.b64encode(f"x-access-token:{self.s.github_token}".encode()).decode()
            env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraheader", "GIT_CONFIG_VALUE_0": f"Authorization: Basic {token}"}
            git("push", f"{self.s.github_git_base.rstrip('/')}/{owner}/{name}.git", "HEAD:refs/heads/main", cwd=repo_dir, env=env)
        head_status, head = self._api("GET", f"/repos/{owner}/{name}/commits/main")
        _, repo = self._api("GET", f"/repos/{owner}/{name}")
        verified = head_status == 200 and head.get("sha") == local and bool(repo.get("html_url"))
        return PublishResult(repo.get("html_url", ""), local, verified, self.name, created)


def pick_publisher(settings: Settings):
    gh = GitHubPublisher(settings)
    if gh.configured():
        return gh
    local = LocalRemotePublisher(settings)
    return local if local.configured() else None

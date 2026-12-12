"""Phase 3: quality gate, approvals, GitHub release. The GitHub adapter is tested against a MOCK API plus real git."""

import subprocess

import pytest

from autofactory.adapters.git import find_git
from autofactory.agents import docs, testing
from autofactory.models import IdeaIn, QualityReview, ReleaseRecord
from helpers import DENTAL, MockGitHub, content, drain, fake_run_checks, make_env, run_until, stage

TOKEN = "ghp_" + "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5"  # fake, test-only


@pytest.fixture(autouse=True)
def fast_checks(monkeypatch):
    monkeypatch.setattr(testing, "run_checks", fake_run_checks)
    monkeypatch.setattr(docs, "run_checks", fake_run_checks)


def submit(coord, **idea_kw):
    return coord.submit_idea(IdeaIn(**{**DENTAL.model_dump(mode="json"), **idea_kw}))["id"]


def pending(coord):
    return [a for a in coord.list_approvals("PENDING")]


def test_quality_review_requires_owner_decisions_not_silently_ready(tmp_path):
    s, db, coord, w = make_env(tmp_path)
    pid = submit(coord)
    drain(w)
    qr = QualityReview.model_validate(content(coord, pid, "quality_review"))
    assert qr.verdict == "needs_owner_decision"
    assert any("licence" in d.lower() for d in qr.owner_decisions) and any("contact" in d.lower() for d in qr.owner_decisions)
    assert any("AC5" in d for d in qr.disclosures) and any("not_implemented" in d for d in qr.disclosures)
    assert all(c.status == "passed" for c in qr.checks)


def test_no_publishing_preference_prepares_a_local_repo_and_pushes_nothing(tmp_path):
    s, db, coord, w = make_env(tmp_path)
    pid = submit(coord)
    drain(w)
    rec = ReleaseRecord.model_validate(content(coord, pid, "github_release"))
    assert rec.status == "READY_TO_PUBLISH" and rec.target == "none" and rec.url is None and not rec.verified
    log = subprocess.run([find_git(), "log", "--oneline"], cwd=rec.local_repo, capture_output=True, text=True).stdout.strip().splitlines()
    assert len(log) == 1 and "Initial release" in log[0]  # one meaningful commit, no filler history
    assert (rec.local_repo and __import__("pathlib").Path(rec.local_repo, ".github", "workflows", "ci.yml").is_file())
    assert coord.get_project(pid)["status"] == "AWAITING_NEXT_STAGE"
    assert db.conn().execute("SELECT COUNT(*) n FROM publications").fetchone()["n"] == 0
    assert "No publishing preference" in " ".join(rec.notes)


def test_public_policy_without_any_remote_is_ready_to_publish_not_fake_success(tmp_path):
    s, db, coord, w = make_env(tmp_path)
    pid = submit(coord, publishing_preference="public_open_source")
    drain(w)
    rec = ReleaseRecord.model_validate(content(coord, pid, "github_release"))
    assert rec.status == "READY_TO_PUBLISH" and rec.visibility == "public" and "No GitHub credential" in " ".join(rec.notes)


def test_publishing_needs_approval_then_pushes_and_verifies(tmp_path):
    remote = tmp_path / "remote"
    s, db, coord, w = make_env(tmp_path, release_remote_dir=str(remote))
    pid = submit(coord, publishing_preference="public_open_source")
    drain(w)
    p = coord.get_project(pid)
    assert p["status"] == "BLOCKED" and "AWAITING APPROVAL" in stage(p, "github_release")["job"]["blocked_reason"]
    [apr] = pending(coord)
    assert apr["action"] == "publish_release" and "licence" in apr["summary"].lower()
    assert not remote.exists()  # nothing was pushed while waiting
    assert drain(w) == 0  # and the worker does not spin on a parked job
    assert coord.decide_approval(apr["id"], True) is True
    assert coord.decide_approval(apr["id"], True) is False  # decisions are final
    drain(w)
    p = coord.get_project(pid)
    rec = ReleaseRecord.model_validate(content(coord, pid, "github_release"))
    assert p["status"] == "AWAITING_NEXT_STAGE" and rec.status == "PUBLISHED" and rec.verified and rec.target == "local_remote"
    assert "not a public release" in " ".join(rec.notes).lower()
    bare = next(remote.glob("*.git"))
    head = subprocess.run([find_git(), "--git-dir", str(bare), "rev-parse", "refs/heads/main"], capture_output=True, text=True).stdout.strip()
    assert head == rec.commit_sha
    [pub] = db.conn().execute("SELECT * FROM publications").fetchall()
    assert pub["kind"] == "repo" and pub["status"] == "PUBLISHED" and pub["idempotency_key"].endswith(rec.commit_sha)


def test_rejected_release_is_cancelled_and_nothing_is_pushed(tmp_path):
    remote = tmp_path / "remote"
    s, db, coord, w = make_env(tmp_path, release_remote_dir=str(remote))
    pid = submit(coord, publishing_preference="private_commercial")
    drain(w)
    [apr] = pending(coord)
    assert coord.decide_approval(apr["id"], False)
    drain(w)
    j = stage(coord.get_project(pid), "github_release")["job"]
    assert j["status"] == "CANCELLED" and not remote.exists()
    assert coord.retry_job(j["id"])  # retrying does not bypass the rejection
    drain(w)
    j = stage(coord.get_project(pid), "github_release")["job"]
    assert j["status"] == "BLOCKED" and "rejected" in j["blocked_reason"] and not remote.exists()


def test_initial_public_release_can_be_preauthorised_only_when_verdict_is_ready(tmp_path):
    remote = tmp_path / "remote"
    s, db, coord, w = make_env(tmp_path, release_remote_dir=str(remote), auto_approve_first_public_release=True)
    pid = submit(coord, publishing_preference="public_open_source")
    drain(w)
    # licence and contact are unconfirmed, so the verdict is not 'ready' and auto-approval must NOT apply
    assert coord.get_project(pid)["status"] == "BLOCKED" and len(pending(coord)) == 1 and not remote.exists()


def test_preauthorised_release_with_owner_decisions_settled_publishes_without_asking(tmp_path):
    remote = tmp_path / "remote"
    s, db, coord, w = make_env(tmp_path, release_remote_dir=str(remote), auto_approve_first_public_release=True,
                               license_confirmed=True, owner_contact="owner@example.invalid")
    pid = submit(coord, publishing_preference="public_open_source")
    drain(w)
    rec = ReleaseRecord.model_validate(content(coord, pid, "github_release"))
    assert rec.status == "PUBLISHED" and not pending(coord) and "auto-authorised" in " ".join(rec.notes)


def test_private_policy_never_auto_approves(tmp_path):
    remote = tmp_path / "remote"
    s, db, coord, w = make_env(tmp_path, release_remote_dir=str(remote), auto_approve_first_public_release=True,
                               license_confirmed=True, owner_contact="owner@example.invalid")
    pid = submit(coord, publishing_preference="private_client_specific")
    drain(w)
    assert coord.get_project(pid)["status"] == "BLOCKED" and len(pending(coord)) == 1 and not remote.exists()


def test_secret_in_package_blocks_the_release(tmp_path):
    remote = tmp_path / "remote"
    s, db, coord, w = make_env(tmp_path, release_remote_dir=str(remote))
    pid = submit(coord, publishing_preference="public_open_source")
    run_until(coord, w, pid, "documentation")
    (s.home / "workspaces" / pid / "package" / "leadflow" / "config_leak.py").write_text(f'TOKEN = "{TOKEN}"\n')
    drain(w)
    p = coord.get_project(pid)
    assert p["status"] == "BLOCKED"
    assert stage(p, "quality_review")["display_status"] != "SUCCEEDED" or stage(p, "github_release")["display_status"] != "SUCCEEDED"
    assert not remote.exists() and not pending(coord)
    qr_job = stage(p, "quality_review")["display_status"]
    assert qr_job in ("SUCCEEDED", "FAILED", "DEAD", "BLOCKED")
    if qr_job == "SUCCEEDED":  # review flagged not_ready; release refused it
        assert QualityReview.model_validate(content(coord, pid, "quality_review")).verdict == "not_ready"
        assert "release blocked" in stage(p, "github_release")["job"]["blocked_reason"]


def test_failed_tests_never_reach_release(tmp_path, monkeypatch):
    def failing(pkg, ws):
        r = fake_run_checks(pkg, ws)
        r["checks"][2] = type(r["checks"][2])(name="unit_tests", status="failed", detail="1 failing: test_x")
        r["per_module"]["tests.test_service"] = (9, 1)
        return r

    monkeypatch.setattr(testing, "run_checks", failing)
    s, db, coord, w = make_env(tmp_path, release_remote_dir=str(tmp_path / "remote"))
    pid = submit(coord, publishing_preference="public_open_source")
    drain(w)
    p = coord.get_project(pid)
    assert p["status"] == "BLOCKED" and stage(p, "build_test")["display_status"] == "BLOCKED"
    assert stage(p, "quality_review")["display_status"] == "PENDING" and stage(p, "github_release")["display_status"] == "PENDING"
    assert not (tmp_path / "remote").exists()


# ---- GitHub adapter against the mock API ----


@pytest.fixture
def gh(tmp_path):
    m = MockGitHub(tmp_path / "gh", TOKEN, "factory-owner")
    yield m
    m.stop()


def github_env(tmp_path, gh, token=TOKEN):
    return make_env(tmp_path, github_token=token, github_owner="factory-owner", github_api_url=gh.api_url, github_git_base=gh.git_base)


def test_github_release_creates_repo_pushes_and_verifies_through_the_api(tmp_path, gh):
    s, db, coord, w = github_env(tmp_path, gh)
    pid = submit(coord, publishing_preference="public_open_source")
    drain(w)
    [apr] = pending(coord)
    coord.decide_approval(apr["id"], True)
    drain(w)
    rec = ReleaseRecord.model_validate(content(coord, pid, "github_release"))
    assert rec.status == "PUBLISHED" and rec.target == "github" and rec.verified
    assert rec.url.startswith("https://github.example/factory-owner/")
    assert gh.head(rec.repo_name) == rec.commit_sha
    assert rec.proof_level == "Tested against a mock only"  # never claims more than it proved
    assert ("POST", "/user/repos") in gh.calls and any(c[1].endswith("/commits/main") for c in gh.calls)


def test_the_token_never_appears_in_events_artifacts_logs_or_the_repo(tmp_path, gh):
    s, db, coord, w = github_env(tmp_path, gh)
    pid = submit(coord, publishing_preference="public_open_source")
    drain(w)
    coord.decide_approval(pending(coord)[0]["id"], True)
    drain(w)
    blob = "\n".join(str(dict(r)) for r in db.conn().execute("SELECT message, data_json FROM events"))
    blob += "\n".join(f.read_text(errors="ignore") for f in s.home.rglob("*") if f.is_file() and f.suffix in {".json", ".jsonl", ".md", ".py", ".yml"})
    assert TOKEN not in blob and TOKEN[4:] not in blob
    assert pid in blob


def test_bad_credential_blocks_instead_of_retrying_forever(tmp_path, gh):
    s, db, coord, w = github_env(tmp_path, gh, token="ghp_" + "z" * 30)
    pid = submit(coord, publishing_preference="public_open_source")
    drain(w)
    coord.decide_approval(pending(coord)[0]["id"], True)
    drain(w)
    j = stage(coord.get_project(pid), "github_release")["job"]
    assert j["status"] == "BLOCKED" and "credential" in j["blocked_reason"]


def test_existing_repo_with_different_history_is_never_overwritten(tmp_path, gh):
    s, db, coord, w = github_env(tmp_path, gh)
    pid = submit(coord, publishing_preference="public_open_source")
    run_until(coord, w, pid, "quality_review")
    name = "whatsapp-lead-enquiry-automation-for-a-fictional-dental-clinic"[:60].strip("-")
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run([find_git(), "init", "-b", "main"], cwd=other, capture_output=True, check=True)
    (other / "x.txt").write_text("someone else's work")
    for cmd in (["add", "-A"], ["-c", "user.name=x", "-c", "user.email=x@x.invalid", "commit", "-m", "theirs"]):
        subprocess.run([find_git(), *cmd], cwd=other, capture_output=True, check=True)
    bare = tmp_path / "gh" / "factory-owner" / f"{name}.git"
    bare.parent.mkdir(parents=True)
    subprocess.run([find_git(), "clone", "--bare", str(other), str(bare)], capture_output=True, check=True)
    before = gh.head(name)
    drain(w)
    coord.decide_approval(pending(coord)[0]["id"], True)
    drain(w)
    j = stage(coord.get_project(pid), "github_release")["job"]
    assert j["status"] == "DEAD" and "different history" in j["last_error"]
    assert gh.head(name) == before


def test_publishing_twice_is_idempotent(tmp_path, gh):
    s, db, coord, w = github_env(tmp_path, gh)
    pid = submit(coord, publishing_preference="public_open_source")
    drain(w)
    coord.decide_approval(pending(coord)[0]["id"], True)
    drain(w)
    rec = ReleaseRecord.model_validate(content(coord, pid, "github_release"))
    from autofactory.adapters.git import GitHubPublisher

    again = GitHubPublisher(s).publish(__import__("pathlib").Path(rec.local_repo), rec.repo_name, False, "x")
    assert again.verified and not again.created and again.sha == rec.commit_sha
    assert sum(1 for c in gh.calls if c == ("POST", "/user/repos")) == 1


def test_intake_idea_enum_for_publishing_policy_is_validated():
    with pytest.raises(ValueError):
        IdeaIn(idea="valid idea text", publishing_preference="sell_my_soul")

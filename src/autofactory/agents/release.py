"""Quality review gate and GitHub release (Module G).

Rules: a release is blocked unless tests passed, nothing secret-like is in the files, and the package on disk is
the one that was tested. Publishing outward needs the owner's approval, except an initial PUBLIC release which the
owner may pre-authorise (FACTORY_AUTO_APPROVE_FIRST_PUBLIC_RELEASE=1) when the review verdict is 'ready'.
Without credentials or a remote the result is READY_TO_PUBLISH with a prepared local repo, never a fake success.
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from pathlib import Path

from ..adapters import git as gitmod
from ..models import CheckResult, GeneratedBy, QualityReview, ReleaseRecord
from . import AgentContext, ApprovalRequired, BlockedError, HandlerResult, Usage
from .generation import package_dir
from .testing import secret_scan

GEN = GeneratedBy(method="template", provider="template", model=None)
PUBLIC = {"public_open_source", "public_demo_paid_install", "public_template_paid_custom"}
ACTION = "publish_release"


def run_quality_review(ctx: AgentContext) -> HandlerResult:
    rep, pkg_m, design = ctx.prior["build_test"], ctx.prior["documentation"], ctx.prior["design"]
    pkg = package_dir(ctx)
    checks: list[CheckResult] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append(CheckResult(name=name, status="passed" if ok else "failed", detail=detail))

    add("tests_passed", rep["status"] == "passed" and rep["tests_failed"] == 0, f"{rep['tests_run']} tests, status {rep['status']}")
    failed = [c["name"] for c in rep["checks"] if c["status"] == "failed"]
    add("no_failed_checks", not failed, "all build checks passed" if not failed else f"failed: {failed}")
    zp = Path(pkg_m["zip_path"])
    add("package_integrity", zp.is_file() and hashlib.sha256(zp.read_bytes()).hexdigest() == pkg_m["zip_sha256"], "package zip matches the tested hash")
    sec = secret_scan(pkg)
    checks.append(CheckResult(name="secret_scan", status=sec.status, detail=sec.detail))
    readme = zipfile.ZipFile(zp).read("README.md").decode("utf-8").lower() if zp.is_file() else ""
    add("readme_states_status_and_limits", "tested locally" in readme and "not implemented" in readme and "## limitations" in readme, "README declares proven status, unbuilt integrations and limitations")

    disclosures = [f"{c['criterion_id']} is {c['status']}: {c['evidence']}" for c in rep["acceptance"] if c["status"] != "passed"]
    disclosures += [f"Integration '{i['name']}' is {i['state']}: {i['note']}" for i in design["integration_status"]]
    if rep.get("fault_injected"):
        disclosures.append(f"Generated with a deliberate demo fault ('{rep['fault_injected']}') that the repair loop fixed; see docs/TEST_REPORT.md.")
    if any(c["status"] == "failed" for c in rep["acceptance"]):
        checks.append(CheckResult(name="acceptance_criteria", status="failed", detail="a criterion failed"))

    decisions = []
    if not ctx.settings.license_confirmed:
        decisions.append("Confirm the licence: the factory defaulted to MIT (set FACTORY_LICENSE_CONFIRMED=1 once decided).")
    if not ctx.settings.owner_contact:
        decisions.append("Provide the contact shown for custom-implementation requests (FACTORY_OWNER_CONTACT); the README currently has a placeholder.")
    if not ctx.idea.publishing_preference:
        decisions.append("Choose a publishing policy for this project; until then nothing is pushed anywhere.")
    verdict = "not_ready" if any(c.status == "failed" for c in checks) else ("needs_owner_decision" if decisions else "ready")
    qr = QualityReview(generated_by=GEN, verdict=verdict, checks=checks, disclosures=disclosures, owner_decisions=decisions)
    return HandlerResult(qr, Usage(provider="heuristic", usd=0.0, estimated=False))


def _slug(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return (s or "automation")[:60]


def run_release(ctx: AgentContext) -> HandlerResult:
    qr, pkg_m, design = ctx.prior["quality_review"], ctx.prior["documentation"], ctx.prior["design"]
    if qr["verdict"] == "not_ready":
        raise BlockedError("release blocked: quality review is not_ready (" + "; ".join(c["name"] for c in qr["checks"] if c["status"] == "failed") + ")")
    pkg = package_dir(ctx)
    gates = [CheckResult(name="quality_review", status="passed", detail=f"verdict {qr['verdict']}")]
    sec = secret_scan(pkg)  # fresh scan of what will actually be pushed
    gates.append(sec)
    if sec.status != "passed":
        raise BlockedError("release blocked: " + sec.detail)
    zp = Path(pkg_m["zip_path"])
    if not zp.is_file() or hashlib.sha256(zp.read_bytes()).hexdigest() != pkg_m["zip_sha256"]:
        raise BlockedError("release blocked: package on disk does not match the tested package")
    gates.append(CheckResult(name="package_integrity", status="passed", detail="matches tested hash"))

    name = _slug(ctx.project_title or ctx.idea.title or ctx.idea.idea)
    policy = ctx.idea.publishing_preference
    visibility = "public" if (policy.value if policy else "") in PUBLIC else "private"
    repo_dir = ctx.workspace / "release" / name
    # commit time is pinned to the tested package's creation time so a retry rebuilds the identical commit
    sha = gitmod.prepare_repo(pkg, repo_dir, f"Initial release: {design['template_id']} v{design['template_version']} ({ctx.project_title or name})", "v0.1.0",
                              commit_epoch=int(zp.stat().st_mtime))
    notes = ["CI workflow generated at .github/workflows/ci.yml; it has NOT been run on GitHub."]
    publisher = gitmod.pick_publisher(ctx.settings)

    def record(status, target, url=None, verified=False, proof="Tested locally") -> HandlerResult:
        rec = ReleaseRecord(generated_by=GEN, status=status, target=target, repo_name=name, visibility=visibility, local_repo=str(repo_dir),
                            commit_sha=sha, url=url, verified=verified, proof_level=proof, ci_workflow=".github/workflows/ci.yml", notes=notes, gates=gates)
        return HandlerResult(rec, Usage(provider="heuristic", usd=0.0, estimated=False))

    if policy is None:
        notes.append("No publishing preference set: local repo prepared, nothing pushed.")
        return record("READY_TO_PUBLISH", "none")
    if publisher is None:
        notes.append("No GitHub credential (FACTORY_GITHUB_TOKEN + FACTORY_GITHUB_OWNER) and no local remote configured: local repo prepared, nothing pushed.")
        return record("READY_TO_PUBLISH", "none")

    status = ctx.approvals.get(ACTION)
    if status == "REJECTED":
        raise BlockedError("the owner rejected this release")
    if status != "APPROVED":
        auto = visibility == "public" and ctx.settings.auto_approve_first_public_release and qr["verdict"] == "ready"
        if not auto:
            raise ApprovalRequired(
                ACTION,
                f"Publish '{name}' as a {visibility} repository via {publisher.name}. Quality verdict: {qr['verdict']}. "
                + ("Owner decisions pending: " + " ".join(qr["owner_decisions"]) if qr["owner_decisions"] else "No open owner decisions."),
            )
        notes.append("Initial public release auto-authorised by owner configuration.")
    result = publisher.publish(repo_dir, name, visibility == "private", f"{design['template_id']} automation generated by the Automation Factory")
    if not result.verified:
        raise RuntimeError("push completed but the remote head does not match the local commit")
    gates.append(CheckResult(name="remote_verified", status="passed", detail="remote main head equals the local commit"))
    if publisher.name == "github":
        proof = "Tested against a mock only" if "api.github.com" not in ctx.settings.github_api_url else "Deployed"
        notes.append("Verified through the GitHub API (repo exists, main head sha matches).")
    else:
        proof = "Tested locally"
        notes.append("Pushed to a LOCAL bare remote, not GitHub. This is not a public release.")
    return record("PUBLISHED", "github" if publisher.name == "github" else "local_remote", result.url, True, proof)

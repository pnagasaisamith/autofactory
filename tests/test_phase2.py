"""Phase 2: design, template generation, sandboxed testing, bounded repair, escalation, packaging.

These tests run the real sandbox, so they are slower than the Phase 1 tests (about a minute in total).
"""

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from autofactory import templates
from autofactory.agents import AgentContext, testing
from autofactory.agents.generation import hash_tree
from autofactory.config import Settings
from autofactory.db import Database
from autofactory.models import IdeaIn, PackageManifest, TestReport
from autofactory.pipeline import Coordinator
from autofactory.worker import Worker
from conftest import IDEA

FAULT = "classify_urgency_inverted"


def run_project(tmp_path, idea=IDEA, fault="", **settings_kw):
    s = Settings.from_env(home=tmp_path / "data", backoff_base=0.0, backoff_cap=0.0, demo_inject_fault=fault, **settings_kw)
    db = Database(s.db_path)
    coord = Coordinator(db, s)
    worker = Worker(db, s, coord)
    pid = coord.submit_idea(idea)["id"]
    while worker.run_once():
        pass
    return s, db, coord, pid


def stage(project, name):
    return next(s for s in project["stages"] if s["name"] == name)


def content(coord, pid, kind):
    p = coord.get_project(pid)
    return coord.artifact_content(pid, next(a["id"] for a in p["artifacts"] if a["kind"] == kind))


# ---- one full run with an injected fault: covers design, generation, test, repair, regression, packaging ----


@pytest.fixture(scope="module")
def faulted(tmp_path_factory):
    return run_project(tmp_path_factory.mktemp("faulted"), fault=FAULT)


def test_full_pipeline_with_injected_fault_ends_packaged(faulted):
    s, db, coord, pid = faulted
    p = coord.get_project(pid)
    assert p["status"] == "AWAITING_NEXT_STAGE"
    for name in ("design", "generation", "build_test", "self_repair", "documentation"):
        assert stage(p, name)["display_status"] == "SUCCEEDED", name
    assert stage(p, "social_publish")["display_status"] == "MODULE"


def test_tests_caught_the_fault_and_repair_fixed_it_with_regression(faulted):
    s, db, coord, pid = faulted
    rep = TestReport.model_validate(content(coord, pid, "build_test"))
    assert rep.fault_injected == FAULT and rep.status == "passed"
    assert len(rep.repair_rounds) == 1 and rep.repair_rounds[0].files_changed == ["leadflow/classify.py"]
    assert "test_emergency_is_high_urgency" in rep.repair_rounds[0].failure_summary
    assert rep.tests_run >= 30 and rep.tests_failed == 0
    assert rep.proof_level == "Tested locally"  # never stronger than what was run
    by_name = {c.name: c for c in rep.checks}
    assert by_name["unit_tests"].status == "passed" and by_name["secret_scan"].status == "passed"
    assert by_name["type_check"].status == "not_run"  # not silently reported as passed
    assert rep.sandbox["network"] == "NOT restricted" and rep.sandbox["env"] == "scrubbed"


def test_acceptance_criteria_are_mapped_and_unmet_ones_are_not_hidden(faulted):
    s, db, coord, pid = faulted
    rep = TestReport.model_validate(content(coord, pid, "build_test"))
    status = {c.criterion_id: c.status for c in rep.acceptance}
    assert status["AC1"] == status["AC2"] == status["AC3"] == status["AC4"] == "passed"
    assert status["AC5"] == "blocked"  # WhatsApp webhook is not built; the report says so


def test_demo_fault_is_visible_in_logs_and_readme(faulted):
    s, db, coord, pid = faulted
    msgs = [e["message"] for e in db.conn().execute("SELECT message FROM events WHERE project_id=?", (pid,))]
    assert any("DEMO FAULT" in m for m in msgs) and any(m.startswith("Repair round 1") for m in msgs)
    zip_path = Path(PackageManifest.model_validate(content(coord, pid, "documentation")).zip_path)
    readme = zipfile.ZipFile(zip_path).read("README.md").decode()
    assert "deliberately injected a known fault" in readme


def test_package_is_verified_and_runs_outside_the_factory(faulted, tmp_path):
    """Independent check: unzip somewhere fresh and run the shipped tests and demo with a plain interpreter."""
    s, db, coord, pid = faulted
    m = PackageManifest.model_validate(content(coord, pid, "documentation"))
    assert m.proof_level == "Tested locally" and m.regression.status == "passed"
    assert all(i.state == "not_implemented" for i in m.integration_status)  # nothing claimed live
    out = tmp_path / "unzipped"
    zipfile.ZipFile(m.zip_path).extractall(out)
    r = subprocess.run([sys.executable, "-E", "-B", "-m", "unittest", "discover", "-s", "tests", "-t", "."], cwd=out, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-500:]
    r = subprocess.run([sys.executable, "-E", "-B", "demo.py"], cwd=out, capture_output=True, text=True)
    assert r.returncode == 0 and "emergency" in r.stdout and "duplicate=True" in r.stdout
    example = json.loads((out / "examples" / "response.json").read_text())
    assert example["sent"] is False and example["draft_reply"]["requires_human_approval"] is True


def test_readme_covers_the_required_sections_and_states_limits(faulted):
    s, db, coord, pid = faulted
    m = PackageManifest.model_validate(content(coord, pid, "documentation"))
    readme = zipfile.ZipFile(m.zip_path).read("README.md").decode()
    for heading in ("## Problem", "## What it does", "## Features", "## Architecture", "## Prerequisites", "## Setup and configuration",
                    "## Run", "## Test", "## Limitations", "## Costs and provider dependencies", "## Troubleshooting", "## Request a custom implementation"):
        assert heading in readme, heading
    assert "tested locally" in readme.lower() and "not implemented" in readme.lower()
    assert "mermaid" in zipfile.ZipFile(m.zip_path).read("docs/ARCHITECTURE.md").decode()


def test_package_endpoint_serves_the_verified_zip(faulted):
    from fastapi.testclient import TestClient

    from autofactory.api import create_app

    s, db, coord, pid = faulted
    with TestClient(create_app(s, start_workers=False), base_url="http://127.0.0.1:8765") as c:
        c.headers["X-Factory-Token"] = s.admin_token()
        r = c.get(f"/api/projects/{pid}/package")
        assert r.status_code == 200 and r.content[:2] == b"PK"


# ---- blocking and escalation ----


def test_idea_without_a_matching_template_is_blocked_honestly(tmp_path):
    s, db, coord, pid = run_project(tmp_path, IdeaIn(idea="A voice agent that phones suppliers about invoices", problem="Chasing invoices", solution="Call and log outcomes"))
    p = coord.get_project(pid)
    assert p["status"] == "BLOCKED" and stage(p, "design")["display_status"] == "BLOCKED"
    assert "No generation template matches" in stage(p, "design")["job"]["blocked_reason"]
    assert stage(p, "generation")["display_status"] == "PENDING"  # did not run ahead


@pytest.fixture
def generated_package(tmp_path):
    ws = tmp_path / "ws"
    pkg = ws / "package"
    pkg.mkdir(parents=True)
    tpl = templates.REGISTRY["lead_enquiry"]
    tpl.render(pkg, FAULT)
    ctx = AgentContext(
        "prj_t", IDEA, Settings.from_env(home=tmp_path / "data", max_repairs=2), workspace=ws,
        prior={
            "design": {"template_id": "lead_enquiry", "integration_status": []},
            "generation": {"fault_injected": FAULT},
            "research_prd": {"acceptance_criteria": [{"id": "AC1", "statement": "s"}]},
        },
    )
    return ctx, pkg


def test_unrepairable_failure_escalates_instead_of_looping(generated_package, monkeypatch):
    ctx, pkg = generated_package
    monkeypatch.setattr(testing, "repair", lambda tpl, pkg, result: ("no repair available", []))
    rep = testing.run_build_test(ctx).output
    assert rep.status == "failed_escalated" and rep.escalation and rep.proof_level == "Generated"
    assert len(rep.repair_rounds) == 1  # gave up as soon as nothing could be changed
    assert rep.tests_failed > 0


def test_repair_attempts_are_bounded_even_if_each_round_changes_something(generated_package, monkeypatch):
    ctx, pkg = generated_package
    calls = []

    def useless_repair(tpl, pkg, result):
        calls.append(1)
        return "changed something irrelevant", ["leadflow/__init__.py"]

    monkeypatch.setattr(testing, "repair", useless_repair)
    ctx.settings = Settings.from_env(home=ctx.settings.home, max_repairs=2)
    rep = testing.run_build_test(ctx).output
    assert rep.status == "failed_escalated" and len(calls) == 2 == len(rep.repair_rounds)
    assert "after 2 repair attempt" in rep.escalation


def test_escalation_blocks_the_job_and_saves_the_report(tmp_path, monkeypatch):
    monkeypatch.setattr(testing, "repair", lambda tpl, pkg, result: ("no repair available", []))
    s, db, coord, pid = run_project(tmp_path, fault=FAULT)
    p = coord.get_project(pid)
    assert p["status"] == "BLOCKED"
    j = stage(p, "build_test")["job"]
    assert j["status"] == "BLOCKED" and j["blocked_reason"].startswith("ESCALATED")
    assert stage(p, "self_repair")["display_status"] == "ESCALATED"
    assert stage(p, "documentation")["display_status"] == "PENDING"  # nothing is packaged from a failing build
    rep = TestReport.model_validate(content(coord, pid, "build_test"))
    assert rep.status == "failed_escalated"
    assert coord.package_path(pid) is None


# ---- checks themselves ----


def test_static_scan_flags_banned_calls_imports_and_third_party_deps(tmp_path):
    (tmp_path / "leadflow").mkdir()
    (tmp_path / "leadflow" / "bad.py").write_text("import subprocess\nimport requests\nx = eval('1')\nimport os\nos.system('echo hi')\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_ok.py").write_text("import urllib.request\nimport unittest\n")
    safety, deps = testing.static_scan(tmp_path)
    assert safety.status == "failed" and "subprocess" in safety.detail and "eval" in safety.detail and "os.system" in safety.detail
    assert "urllib.request" not in safety.detail  # tests may call their own local server
    assert deps.status == "failed" and "requests" in deps.detail


def test_secret_scan_flags_secrets(tmp_path):
    (tmp_path / "config.py").write_text('key = "sk-ant-api03-abcdefghijklmnop"\n')
    assert testing.secret_scan(tmp_path).status == "failed"
    (tmp_path / "config.py").write_text("key = os.environ.get('X')\n")
    assert testing.secret_scan(tmp_path).status == "passed"


def test_a_near_empty_test_suite_is_not_a_pass(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "tests").mkdir()
    (pkg / "tests" / "__init__.py").write_text("")
    (pkg / "tests" / "test_one.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n")
    (pkg / "demo.py").write_text("print('x')\n")
    result = testing.run_checks(pkg, tmp_path)
    unit = next(c for c in result["checks"] if c.name == "unit_tests")
    assert unit.status == "failed" and "minimum" in unit.detail and not testing.passed(result)


def test_generation_is_idempotent_and_hash_tree_matches_disk(tmp_path):
    pkg = tmp_path / "p"
    pkg.mkdir()
    templates.REGISTRY["lead_enquiry"].render(pkg)
    first = {f.path: f.sha256 for f in hash_tree(pkg)}
    shutil.rmtree(pkg)
    pkg.mkdir()
    templates.REGISTRY["lead_enquiry"].render(pkg)
    assert first == {f.path: f.sha256 for f in hash_tree(pkg)}


# ---- configurable project types ----


def test_project_type_is_configurable_through_the_template_registry(tmp_path, monkeypatch):
    root = tmp_path / "tpl"
    (root / "files" / "tests").mkdir(parents=True)
    (root / "files" / "tests" / "test_x.py").write_text("")
    (root / "files" / "app.py").write_text("")
    other = templates.Template(id="reminders", version="1", title="Reminder bot", root=root, required_any=("reminder",), keywords=("appointment",))
    monkeypatch.setitem(templates.REGISTRY, "reminders", other)
    assert templates.find("an appointment reminder bot for tutors").id == "reminders"
    assert templates.find("customer enquiry classifier").id == "lead_enquiry"
    assert templates.find("a game about dragons") is None
    dest = tmp_path / "out"
    assert other.render(dest) == ["app.py", "tests/test_x.py"]
    with pytest.raises(ValueError):
        other.render(dest, fault="nope")

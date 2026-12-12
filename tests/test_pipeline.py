"""Pipeline behaviour: stages run, artifacts are verified, honest labelling, the one-question rule."""

import json

import pytest

from autofactory import artifacts
from autofactory.models import IdeaIn, ProductBrief, RequirementsSpec
from autofactory.pipeline import STAGE_BY_NAME, VerificationError
from conftest import IDEA, drain

pytestmark = pytest.mark.usefixtures("phase1_only")


def stage_status(project, name):
    return next(s["display_status"] for s in project["stages"] if s["name"] == name)


def test_happy_path_runs_both_built_stages(env):
    settings, db, coord, worker = env
    p = coord.submit_idea(IDEA)
    assert p["status"] == "RUNNING" and p["id"].startswith("prj_")
    assert drain(worker) == 2
    p = coord.get_project(p["id"])
    assert p["status"] == "AWAITING_NEXT_STAGE"
    assert stage_status(p, "intake") == stage_status(p, "requirements") == stage_status(p, "research_prd") == "SUCCEEDED"
    assert stage_status(p, "design") == "PENDING" and stage_status(p, "social_publish") == "MODULE"  # nothing is shown as done that has not run
    kinds = {a["kind"]: a for a in p["artifacts"]}
    assert set(kinds) == {"intake", "requirements", "research_prd"}
    assert kinds["requirements"]["proof_level"] == "Generated"


def test_requirements_separates_confirmed_from_assumed_and_labels_method(env):
    settings, db, coord, worker = env
    pid = coord.submit_idea(IDEA)["id"]
    drain(worker)
    art = next(a for a in coord.get_project(pid)["artifacts"] if a["kind"] == "requirements")
    spec = RequirementsSpec.model_validate(coord.artifact_content(pid, art["id"]))
    assert spec.generated_by.method == "heuristic"
    assert all(r.startswith("[owner:") for r in spec.confirmed_requirements)
    assert spec.assumptions and all(a.reversible for a in spec.assumptions)
    assert any("WhatsApp" in i.name for i in spec.integrations)
    # credentials are named, never valued; live use is blocked until they exist
    assert any(c.name == "WHATSAPP_ACCESS_TOKEN" for c in spec.required_credentials)
    assert spec.feasibility.verdict == "feasible_with_blockers"
    assert all(i.status == "unconfigured" for i in spec.integrations)


def test_prd_never_invents_research(env):
    settings, db, coord, worker = env
    pid = coord.submit_idea(IDEA)["id"]
    drain(worker)
    art = next(a for a in coord.get_project(pid)["artifacts"] if a["kind"] == "research_prd")
    brief = ProductBrief.model_validate(coord.artifact_content(pid, art["id"]))
    assert brief.research_status == "not_performed" and brief.research_findings == []
    assert brief.acceptance_criteria and brief.features


def test_prd_model_rejects_findings_without_research():
    spec_kwargs = dict(
        generated_by={"method": "heuristic", "provider": "heuristic"}, research_status="not_performed", research_note="x",
        research_findings=[{"claim": "Competitor X has 10k users", "source_url": "https://example.com/x"}],
        intended_user="u", problem_statement="p", use_cases=[], to_investigate=[], features=[],
        mvp_scope={"in_scope": [], "out_of_scope": []}, user_flows=[], acceptance_criteria=[], test_plan=[],
        deployment_plan=[], customer_value="v",
    )
    with pytest.raises(ValueError):
        ProductBrief(**spec_kwargs)


def test_rough_idea_is_accepted(env):
    settings, db, coord, worker = env
    p = coord.submit_idea(IdeaIn(idea="an AI thing for my uncle's shop that answers customers on WhatsApp"))
    drain(worker)
    assert coord.get_project(p["id"])["status"] == "AWAITING_NEXT_STAGE"


def test_vague_idea_asks_exactly_one_question_then_continues(env):
    settings, db, coord, worker = env
    pid = coord.submit_idea(IdeaIn(idea="make money app"))["id"]
    drain(worker)
    p = coord.get_project(pid)
    assert p["status"] == "NEEDS_INPUT"
    assert stage_status(p, "research_prd") == "PENDING"  # did not run ahead on a guess
    open_q = [q for q in p["questions"] if q["status"] == "OPEN"]
    assert len(open_q) == 1
    coord.answer_question(pid, open_q[0]["id"], "Freelance tutors; the task is to book and remind students of lessons")
    drain(worker)
    p = coord.get_project(pid)
    assert p["status"] == "AWAITING_NEXT_STAGE"
    assert len(p["questions"]) == 1  # never asks a second time
    req = next(a for a in p["artifacts"] if a["kind"] == "requirements")
    assert req["version"] == 2
    spec = RequirementsSpec.model_validate(coord.artifact_content(pid, req["id"]))
    assert any(r.startswith("[owner:answer]") for r in spec.confirmed_requirements)


def test_secret_in_submission_is_redacted_before_storage(env):
    settings, db, coord, worker = env
    secret = "sk-ant-api03-abcdefghijklmnop1234567890"
    p = coord.submit_idea(IdeaIn(idea=f"Reply bot. My key is {secret} use it", solution="token=abcdef123456 ok"))
    blob = json.dumps(coord.get_project(p["id"]))
    assert secret not in blob and "abcdef123456" not in blob
    ev = db.conn().execute("SELECT message FROM events WHERE level='warning' AND source='intake'").fetchone()
    assert ev and "redacted" in ev["message"]
    stored = (settings.artifacts_dir / p["id"]).glob("intake.*.json")
    assert all(secret not in f.read_text() for f in stored)


def test_unverifiable_output_does_not_succeed(env, monkeypatch):
    """Success needs a verified artifact: an output that fails verification is a failed attempt."""
    settings, db, coord, worker = env
    pid = coord.submit_idea(IDEA)["id"]

    def bad_verify(out):
        return ["acceptance criteria missing"]

    monkeypatch.setattr(STAGE_BY_NAME["requirements"], "verify", bad_verify)
    worker.run_once()
    j = db.conn().execute("SELECT * FROM jobs WHERE project_id=? AND stage='requirements'", (pid,)).fetchone()
    assert j["status"] == "QUEUED" and j["attempt"] == 1 and "verification failed" in j["last_error"]
    assert db.conn().execute("SELECT COUNT(*) n FROM artifacts WHERE kind='requirements'").fetchone()["n"] == 0
    drain(worker)  # retries are bounded
    j = db.conn().execute("SELECT * FROM jobs WHERE project_id=? AND stage='requirements'", (pid,)).fetchone()
    assert j["status"] == "DEAD" and j["attempt"] == j["max_attempts"]
    assert coord.get_project(pid)["status"] == "FAILED"


def test_artifact_verification_detects_tampering(env):
    settings, db, coord, worker = env
    spec = RequirementsSpec.model_validate(
        {
            "generated_by": {"method": "heuristic", "provider": "heuristic"}, "summary": "s",
            "confirmed_requirements": ["[owner:idea] x"], "assumptions": [], "missing_requirements": [], "integrations": [],
            "feasibility": {"verdict": "feasible", "reasons": []}, "operating_costs": [], "security_privacy": [],
            "required_credentials": [], "complexity": "low", "smallest_useful_v1": "v1",
        }
    )
    path, sha, _ = artifacts.write_json(settings, "prj_t", "requirements", 1, spec)
    assert artifacts.verify(path, sha, RequirementsSpec) == []
    path.write_text(path.read_text().replace('"low"', '"extreme"'))
    problems = artifacts.verify(path, sha, RequirementsSpec)
    assert any("hash" in p for p in problems) and any("schema" in p for p in problems)


def test_verification_error_is_exported():
    assert issubclass(VerificationError, Exception)

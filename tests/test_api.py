"""HTTP layer: auth, host guard, validation, intake-to-status flow, controls."""

import pytest
from fastapi.testclient import TestClient

from autofactory.api import create_app

pytestmark = pytest.mark.usefixtures("phase1_only")


@pytest.fixture
def client(settings):
    app = create_app(settings, start_workers=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        c.headers["X-Factory-Token"] = settings.admin_token()
        c.app = app
        yield c


def test_requires_token(client):
    r = client.get("/api/overview", headers={"X-Factory-Token": "wrong"})
    assert r.status_code == 401
    assert client.get("/api/health").status_code == 200  # health is the only open route


def test_rejects_foreign_host(settings):
    app = create_app(settings, start_workers=False)
    with TestClient(app, base_url="http://evil.example.com") as c:
        assert c.get("/api/health").status_code == 403


def test_ui_is_served_with_token_injected_and_no_inline_secrets(client, settings):
    html = client.get("/").text
    assert settings.admin_token() in html and "__FACTORY_TOKEN__" not in html


def test_submit_idea_then_watch_status(client):
    r = client.post("/api/projects", json={"idea": "Appointment reminder bot for tutors", "problem": "Students forget lessons"})
    assert r.status_code == 201
    pid = r.json()["id"]
    assert client.get("/api/projects").json()[0]["id"] == pid
    worker = client.app.state.worker
    while worker.run_once():
        pass
    p = client.get(f"/api/projects/{pid}").json()
    assert p["status"] == "AWAITING_NEXT_STAGE"
    kinds = {a["kind"]: a["id"] for a in p["artifacts"]}
    spec = client.get(f"/api/projects/{pid}/artifacts/{kinds['requirements']}").json()
    assert spec["generated_by"]["method"] == "heuristic"
    events = client.get(f"/api/projects/{pid}/events").json()
    assert any("Artifact verified" in e["message"] for e in events)
    ov = client.get("/api/overview").json()
    assert ov["projects"]["total"] == 1 and ov["projects"]["completed_built_stages"] == 1
    # business counters are observed values from the ledgers (zero here because nothing was booked)
    assert ov["business"]["collected_inr"] == 0 and ov["business"]["published_repos"] == 0


@pytest.mark.parametrize(
    "body",
    [{}, {"idea": "ab"}, {"idea": "x" * 5000}, {"idea": "valid idea here", "priority": 9}, {"idea": "valid idea here", "evil": 1}],
)
def test_intake_validation(client, body):
    assert client.post("/api/projects", json=body).status_code == 422


def test_oversized_body_rejected(client):
    r = client.post("/api/projects", content=b"x" * 70_000, headers={"content-type": "application/json"})
    assert r.status_code == 413


def test_controls_and_job_actions(client):
    pid = client.post("/api/projects", json={"idea": "Lead enquiry classifier for a gym"}).json()["id"]
    assert client.post("/api/control/pause-all").json()["global_paused"] is True
    assert client.app.state.worker.run_once() is False
    assert client.post("/api/control/resume-all").json()["global_paused"] is False
    assert client.post("/api/control/nonsense").status_code == 404
    assert client.post(f"/api/projects/{pid}/pause").json()["paused"] == 1
    assert client.post(f"/api/projects/{pid}/resume").json()["paused"] == 0
    job = next(s["job"] for s in client.get(f"/api/projects/{pid}").json()["stages"] if s["name"] == "requirements")
    assert client.post(f"/api/jobs/{job['id']}/retry").status_code == 409  # QUEUED jobs are not retryable
    assert client.post(f"/api/jobs/{job['id']}/cancel").status_code == 200
    assert client.get("/api/projects/prj_missing").status_code == 404


def test_stored_text_is_returned_as_data_not_markup(client):
    payload = "<script>alert(1)</script> Lead bot"
    pid = client.post("/api/projects", json={"idea": payload}).json()["id"]
    assert client.get(f"/api/projects/{pid}").json()["idea"]["idea"] == payload  # stored verbatim; UI uses textContent
    assert "innerHTML" not in client.get("/").text  # the UI never builds markup from stored text

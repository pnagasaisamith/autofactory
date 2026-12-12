"""Phase 6: lead capture with consent, stages, drafts (never sent), proposals the owner prices, honest revenue."""

import time

import pytest
from pydantic import ValidationError

from autofactory.leads import FORBIDDEN_IN_DRAFTS, LeadIn, LeadService
from helpers import DENTAL, drain, make_env

GOOD = dict(name="Priya Example", contact="priya@example.org", consent=True, business="Example Physio", problem="We miss WhatsApp enquiries after 6pm", requested_features="auto-classify and draft replies", budget_text="not sure yet")


def setup(tmp_path, with_campaign=False):
    s, db, coord, w = make_env(tmp_path)
    svc = LeadService(db, s)
    pid = coord.submit_idea(DENTAL)["id"]
    ref = None
    if with_campaign:
        ref = "c1234abcd"
        with db.tx() as c:
            c.execute("INSERT INTO content_items(id,project_id,platform,kind,status,title,caption,hashtags_json,media_path,media_sha256,package_sha256,campaign_ref,url,created_at,updated_at)"
                      " VALUES('cnt_x',?,'instagram','reel','PUBLISHED','t','c','[]','C:/x/reel.mp4','sha','pkg',?,'https://instagram.example/reel/1/',?,?)", (pid, ref, time.time(), time.time()))
            c.execute("INSERT INTO publications(id,project_id,kind,target,url,status,idempotency_key,created_at,updated_at) VALUES('pub1',?,'repo','github','https://github.example/o/r','PUBLISHED','repo:x',?,?)", (pid, time.time(), time.time()))
    return s, db, coord, w, svc, pid, ref


def win_deal(svc, lid, price=30000):
    for st in ("QUALIFIED", "CONTACTED", "DISCOVERY", "PROPOSAL"):
        svc.set_stage(lid, st)
    p = svc.draft_proposal(lid)
    svc.set_price(p["id"], price)
    svc.approve_proposal(p["id"])
    svc.mark_sent(p["id"])
    svc.set_stage(lid, "WON")


def test_lead_requires_consent_and_a_real_contact():
    with pytest.raises(ValidationError):
        LeadIn(**{**GOOD, "consent": False})
    with pytest.raises(ValidationError):
        LeadIn(**{**GOOD, "contact": "call me"})
    with pytest.raises(ValidationError):
        LeadIn(**{**GOOD, "surprise": "x"})
    assert LeadIn(**GOOD).consent is True


def test_capture_creates_a_new_lead_and_dedupes_the_same_contact_and_campaign(tmp_path):
    s, db, coord, w, svc, pid, ref = setup(tmp_path, True)
    a = svc.capture(LeadIn(**GOOD), "form", ref)
    b = svc.capture(LeadIn(**{**GOOD, "name": "Priya E."}), "form", ref)
    assert a["id"] == b["id"] and a["stage"] == "NEW" and len(svc.list()) == 1
    assert svc.capture(LeadIn(**GOOD), "form", None)["id"] != a["id"]  # different campaign context = different lead record


def test_an_enquiry_traces_to_its_project_and_content_campaign(tmp_path):
    s, db, coord, w, svc, pid, ref = setup(tmp_path, True)
    lead = svc.capture(LeadIn(**GOOD), "form", ref)
    t = svc.trace(lead["id"])
    assert t["attributed"] and t["project"]["id"] == pid and t["content"]["id"] == "cnt_x" and t["repo"]["url"] == "https://github.example/o/r"
    assert t["campaign_ref"] == ref and t["source"] == "form"


def test_unknown_campaign_ref_is_not_invented_into_a_link(tmp_path):
    s, db, coord, w, svc, pid, ref = setup(tmp_path, True)
    lead = svc.capture(LeadIn(**GOOD), "form", "c-does-not-exist")
    t = svc.trace(lead["id"])
    assert t["campaign_ref"] is None and t["project"] is None and not t["attributed"]


def test_secrets_pasted_into_a_lead_are_redacted(tmp_path):
    s, db, coord, w, svc, pid, ref = setup(tmp_path)
    lead = svc.capture(LeadIn(**{**GOOD, "problem": "my key is sk-ant-api03-abcdefghijklmnop please use it"}), "manual")
    assert "sk-ant" not in str(lead)


def test_stage_flow_is_enforced_and_final_stages_are_final(tmp_path):
    s, db, coord, w, svc, pid, ref = setup(tmp_path)
    lid = svc.capture(LeadIn(**GOOD), "manual")["id"]
    with pytest.raises(ValueError, match="cannot move"):
        svc.set_stage(lid, "PROPOSAL")
    svc.set_stage(lid, "QUALIFIED")
    svc.set_stage(lid, "LOST")
    with pytest.raises(ValueError, match="final"):
        svc.set_stage(lid, "NEW")
    assert [e["kind"] for e in svc.get(lid)["events"]] == ["captured", "stage", "stage"]


def test_a_deal_cannot_be_won_without_an_owner_approved_priced_proposal(tmp_path):
    s, db, coord, w, svc, pid, ref = setup(tmp_path)
    lid = svc.capture(LeadIn(**GOOD), "manual")["id"]
    for st in ("QUALIFIED", "CONTACTED", "DISCOVERY", "PROPOSAL"):
        svc.set_stage(lid, st)
    with pytest.raises(ValueError, match="approved a priced proposal"):
        svc.set_stage(lid, "WON")
    p = svc.draft_proposal(lid)
    with pytest.raises(ValueError):
        svc.approve_proposal(p["id"])  # no price yet
    with pytest.raises(ValueError):
        svc.mark_sent(p["id"])  # not approved
    svc.set_price(p["id"], 25000)
    svc.approve_proposal(p["id"])
    svc.mark_sent(p["id"])
    svc.set_stage(lid, "WON")


def test_proposal_draft_uses_real_scope_and_never_sets_price_dates_or_trials(tmp_path):
    s, db, coord, w, svc, pid, ref = setup(tmp_path, True)
    from helpers import drain as _drain

    _drain(w, 3)  # run requirements so the project has a real spec
    lid = svc.capture(LeadIn(**GOOD), "form", ref)["id"]
    scope = svc.draft_proposal(lid)["scope"]
    assert "NOT SET" in scope["pricing"] and "NOT SET" in scope["delivery_date"] and scope["free_trial"] == "not offered"
    assert "WHATSAPP_ACCESS_TOKEN" in scope["client_provides_credentials"] and scope["starting_point"]
    assert any("paid" in k.lower() or "usage" in k.lower() or "Meta" in k for k in scope["third_party_costs_paid_by_client_directly"])


def test_drafts_follow_the_owner_rules_and_are_never_sent(tmp_path):
    s, db, coord, w, svc, pid, ref = setup(tmp_path)
    lid = svc.capture(LeadIn(**GOOD), "manual")["id"]
    a = svc.assist(lid)
    low = a["draft_reply"].lower()
    assert not any(bad in low for bad in FORBIDDEN_IN_DRAFTS)
    assert "one-time setup fee" in low and "directly" in low and "We miss WhatsApp enquiries" in a["draft_reply"]
    assert a["status"].startswith("DRAFT_NOT_SENT") and a["classification"] == "likely_fit" and "rule:" in a["classification_basis"]
    thin = svc.capture(LeadIn(name="X Y", contact="x@example.org", consent=True), "manual")
    assert svc.assist(thin["id"])["classification"] == "needs_more_information"


def test_followups_come_due_and_stop_when_the_deal_closes(tmp_path):
    s, db, coord, w, svc, pid, ref = setup(tmp_path)
    lid = svc.capture(LeadIn(**GOOD), "manual")["id"]
    svc.set_followup(lid, time.time() - 60)
    assert [f["id"] for f in svc.due_followups()] == [lid]
    svc.set_stage(lid, "LOST")
    assert svc.due_followups() == []


def test_money_ledgers_booked_collected_cost_and_pipeline_are_never_mixed(tmp_path):
    s, db, coord, w, svc, pid, ref = setup(tmp_path, True)
    won = svc.capture(LeadIn(**GOOD), "form", ref)["id"]
    open_lead = svc.capture(LeadIn(**{**GOOD, "contact": "other@example.org", "name": "Open Lead"}), "form", ref)["id"]
    for st in ("QUALIFIED", "CONTACTED", "DISCOVERY", "PROPOSAL"):
        svc.set_stage(open_lead, st)
    p = svc.draft_proposal(open_lead)
    svc.set_price(p["id"], 90000)
    svc.approve_proposal(p["id"])
    win_deal(svc, won, 30000)
    svc.record_money("booked", 30000, won)
    svc.record_money("collected", 10000, won)
    svc.record_money("cost", 500, None, pid, "domain")
    r = svc.revenue_report()
    assert r["booked_inr"] == 30000 and r["collected_inr"] == 10000 and r["outstanding_inr"] == 20000
    assert r["costs_inr"] == 500 and r["net_cash_inr"] == 9500
    assert r["pipeline_value_inr_ESTIMATE_not_revenue"] == 90000  # reported, but not part of booked or collected
    assert r["per_project"][pid]["collected"] == 10000


def test_money_rules(tmp_path):
    s, db, coord, w, svc, pid, ref = setup(tmp_path)
    lid = svc.capture(LeadIn(**GOOD), "manual")["id"]
    with pytest.raises(ValueError, match="WON"):
        svc.record_money("booked", 1000, lid)
    with pytest.raises(ValueError, match="tied to a lead"):
        svc.record_money("collected", 1000)
    win_deal(svc, lid, 20000)
    with pytest.raises(ValueError, match="exceeds"):
        svc.record_money("booked", 25000, lid)
    with pytest.raises(ValueError, match="more than was booked"):
        svc.record_money("collected", 100, lid)
    svc.record_money("booked", 20000, lid)
    with pytest.raises(ValueError, match="more than was booked"):
        svc.record_money("collected", 20001, lid)
    with pytest.raises(ValueError):
        svc.record_money("bonus", 5, lid)
    with pytest.raises(ValueError):
        svc.record_money("cost", -5)


def test_empty_report_marks_conversion_unavailable_not_zero(tmp_path):
    s, db, coord, w, svc, pid, ref = setup(tmp_path)
    r = svc.revenue_report()
    assert r["conversion_won_over_qualified"] is None and r["booked_inr"] == 0 and r["qualified_enquiries"] == 0


def test_public_form_and_owner_api(tmp_path):
    from fastapi.testclient import TestClient

    from autofactory.api import create_app

    s, db, coord, w, svc, pid, ref = setup(tmp_path, True)
    with TestClient(create_app(s, start_workers=False), base_url="http://127.0.0.1:8765") as c:
        r = c.post(f"/lead/{ref}", json=GOOD)  # public form: no token
        assert r.status_code == 201
        lid = r.json()["id"]
        assert c.post(f"/lead/{ref}", json={**GOOD, "consent": False}).status_code == 422
        assert c.post(f"/lead/{ref}", json={**GOOD, "isAdmin": True}).status_code == 422
        assert c.get("/api/leads").status_code == 401  # reading leads needs the owner token
        c.headers["X-Factory-Token"] = s.admin_token()
        assert c.get(f"/api/leads/{lid}/trace").json()["attributed"] is True
        assert c.post(f"/api/leads/{lid}/stage/won").status_code == 409
        assert c.post(f"/api/leads/{lid}/stage/qualified").status_code == 200
        assert c.get(f"/api/leads/{lid}/assist").json()["status"].startswith("DRAFT_NOT_SENT")
        assert c.get("/api/revenue").json()["conversion_won_over_qualified"] == 0.0
        assert c.get("/api/leads/nope").status_code == 404
        assert c.post("/api/money", json={"kind": "booked", "amount_inr": 5, "lead_id": lid}).status_code == 409


def test_public_form_is_rate_limited(tmp_path):
    from fastapi.testclient import TestClient

    from autofactory.api import create_app

    s, db, coord, w, svc, pid, ref = setup(tmp_path)
    with TestClient(create_app(s, start_workers=False), base_url="http://127.0.0.1:8765") as c:
        codes = [c.post("/lead/direct", json={**GOOD, "contact": f"p{i}@example.org"}).status_code for i in range(25)]
    assert codes.count(201) == 20 and codes.count(429) == 5


def test_leads_do_not_touch_the_pipeline(tmp_path):
    s, db, coord, w, svc, pid, ref = setup(tmp_path)
    svc.capture(LeadIn(**GOOD), "manual")
    assert drain(w, 2) == 2 and coord.get_project(pid)["status"] in ("RUNNING", "AWAITING_NEXT_STAGE", "BLOCKED")

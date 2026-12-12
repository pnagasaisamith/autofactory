"""Phase 5: content queue, approval, calendar, Instagram publishing (MOCK Graph API only), metrics, degraded mode."""

import json
import time
from datetime import UTC, datetime

import pytest

from autofactory.adapters.instagram import InstagramPublisher
from autofactory.content import ContentService
from helpers import DENTAL, MockGraph, make_env

TOKEN = "IGQ" + "x" * 40  # fake, test-only
PUBLIC = "https://media.example.invalid/reels"


@pytest.fixture
def graph():
    g = MockGraph(TOKEN)
    yield g
    g.stop()


def setup(tmp_path, graph=None, **kw):
    if graph:
        kw = {"instagram_token": TOKEN, "instagram_user_id": MockGraph.IG, "instagram_graph_url": graph.url, "public_media_base_url": PUBLIC, **kw}
    s, db, coord, w = make_env(tmp_path, **kw)
    svc = ContentService(db, s, InstagramPublisher(s, sleep=lambda x: None))
    pid = coord.submit_idea(DENTAL)["id"]
    return s, db, coord, svc, pid


def add_item(db, pid, n=1, sha=None, caption="Prototype that drafts replies for human approval."):
    cid = f"cnt_test{n}"
    with db.tx() as c:
        c.execute("INSERT INTO content_items(id,project_id,platform,kind,status,title,caption,hashtags_json,media_path,media_sha256,package_sha256,campaign_ref,created_at,updated_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (cid, pid, "instagram", "reel", "READY_TO_PUBLISH", "t", caption, "[]", "C:/x/reel.mp4", sha or f"sha{n}", "pkg", f"c{n}", time.time(), time.time()))
    return cid


def approve(coord, svc, cid):
    aid = svc.request_approval(cid)
    assert coord.decide_approval(aid, True)


def item(db, cid):
    return dict(db.conn().execute("SELECT * FROM content_items WHERE id=?", (cid,)).fetchone())


def test_nothing_can_be_scheduled_or_published_without_owner_approval(tmp_path, graph):
    s, db, coord, svc, pid = setup(tmp_path, graph)
    cid = add_item(db, pid)
    with pytest.raises(ValueError, match="APPROVED"):
        svc.schedule(cid, time.time())
    assert svc.publish_due(time.time() + 10) == []
    aid = svc.request_approval(cid)
    assert item(db, cid)["status"] == "AWAITING_APPROVAL"
    assert "NOT the owner's authorised voice" in coord.list_approvals("PENDING")[0]["summary"]
    assert coord.decide_approval(aid, True) and item(db, cid)["status"] == "APPROVED"


def test_rejected_item_cannot_be_scheduled(tmp_path, graph):
    s, db, coord, svc, pid = setup(tmp_path, graph)
    cid = add_item(db, pid)
    coord.decide_approval(svc.request_approval(cid), False)
    assert item(db, cid)["status"] == "REJECTED"
    with pytest.raises(ValueError):
        svc.schedule(cid, time.time())


def test_without_credentials_the_reel_stays_ready_to_publish_with_reasons_and_a_notification(tmp_path):
    s, db, coord, svc, pid = setup(tmp_path)  # no token, no account id, no public URL
    cid = add_item(db, pid)
    approve(coord, svc, cid)
    svc.schedule(cid, time.time() - 1)
    assert svc.publish_due() == [(cid, "blocked")]
    it = item(db, cid)
    assert it["status"] == "READY_TO_PUBLISH" and it["external_id"] is None and it["url"] is None  # never a false success
    for reason in ("access token", "account id", "public URL"):
        assert reason in it["last_error"]
    notes = [json.loads(line) for line in (s.home / "notifications.jsonl").read_text().splitlines()]
    assert notes and notes[-1]["kind"] == "publish_blocked"
    assert db.conn().execute("SELECT COUNT(*) n FROM publications").fetchone()["n"] == 0


def test_publish_through_the_adapter_creates_a_reel_container_then_publishes_and_verifies(tmp_path, graph):
    s, db, coord, svc, pid = setup(tmp_path, graph)
    cid = add_item(db, pid)
    approve(coord, svc, cid)
    svc.schedule(cid, time.time() - 1)
    assert svc.publish_due() == [(cid, "published")]
    it = item(db, cid)
    assert it["status"] == "PUBLISHED" and it["url"] == "https://instagram.example/reel/media1/" and it["external_id"] == "media1"
    [c] = graph.containers.values()
    assert c["media_type"] == "REELS" and c["is_ai_generated"] == "true" and c["video_url"].startswith(PUBLIC + "/") and c["caption"] == it["caption"]
    assert len(graph.posts) == 1
    assert not any(TOKEN in path for _, path in graph.requests)  # the token is never in a URL
    [pub] = db.conn().execute("SELECT * FROM publications WHERE kind='post'").fetchall()
    assert pub["status"] == "PUBLISHED" and pub["idempotency_key"] == f"post:{cid}"


def test_processing_is_polled_until_finished(tmp_path, graph):
    graph.progress_polls = 3
    s, db, coord, svc, pid = setup(tmp_path, graph)
    cid = add_item(db, pid)
    approve(coord, svc, cid)
    svc.schedule(cid, time.time() - 1)
    svc.publish_due()
    polls = [r for r in graph.requests if "status_code" in r[1]]
    assert len(polls) == 4 and item(db, cid)["status"] == "PUBLISHED"


def test_a_transient_publish_failure_resumes_the_same_container_and_posts_once(tmp_path, graph):
    graph.fail_publish_times = 1
    s, db, coord, svc, pid = setup(tmp_path, graph)
    cid = add_item(db, pid)
    approve(coord, svc, cid)
    svc.schedule(cid, time.time() - 1)
    assert svc.publish_due() == [(cid, "scheduled")]  # transient: stays scheduled
    assert item(db, cid)["status"] == "SCHEDULED" and "transient" in item(db, cid)["last_error"]
    assert svc.publish_due() == [(cid, "published")]
    assert len(graph.containers) == 1 and len(graph.posts) == 1  # no second container, no duplicate post


def test_failure_after_the_api_published_does_not_publish_again(tmp_path, graph):
    graph.fail_permalink_times = 1  # media_publish succeeded, then verification failed
    s, db, coord, svc, pid = setup(tmp_path, graph)
    cid = add_item(db, pid)
    approve(coord, svc, cid)
    svc.schedule(cid, time.time() - 1)
    svc.publish_due()
    assert len(graph.posts) == 1 and item(db, cid)["status"] == "SCHEDULED"
    svc.publish_due()
    assert len(graph.posts) == 1 and item(db, cid)["status"] == "PUBLISHED"


def test_a_crash_before_the_media_id_was_saved_is_caught_by_the_recent_media_check(tmp_path, graph):
    s, db, coord, svc, pid = setup(tmp_path, graph)
    cid = add_item(db, pid, caption="Same caption as an earlier crashed attempt.")
    graph.posts.append({"id": "media-earlier", "caption": "Same caption as an earlier crashed attempt.", "permalink": "https://instagram.example/reel/earlier/"})
    approve(coord, svc, cid)
    svc.schedule(cid, time.time() - 1)
    svc.publish_due()
    assert len(graph.posts) == 1 and item(db, cid)["external_id"] == "media-earlier"


def test_publishing_twice_in_a_row_is_a_noop(tmp_path, graph):
    s, db, coord, svc, pid = setup(tmp_path, graph)
    cid = add_item(db, pid)
    approve(coord, svc, cid)
    svc.schedule(cid, time.time() - 1)
    svc.publish_due()
    assert svc.publish_one(cid) == "skipped" and svc.publish_due() == []
    assert len(graph.posts) == 1


def test_quota_exhausted_waits_instead_of_publishing(tmp_path, graph):
    graph.quota_usage = 100
    s, db, coord, svc, pid = setup(tmp_path, graph)
    cid = add_item(db, pid)
    approve(coord, svc, cid)
    svc.schedule(cid, time.time() - 1)
    assert svc.publish_due() == [(cid, "scheduled")] and not graph.containers and "quota" in item(db, cid)["last_error"]


def test_a_rejected_credential_blocks_instead_of_retrying_forever(tmp_path, graph):
    s, db, coord, svc, pid = setup(tmp_path, graph, instagram_token="wrong-token-value-123")
    cid = add_item(db, pid)
    approve(coord, svc, cid)
    svc.schedule(cid, time.time() - 1)
    assert svc.publish_due() == [(cid, "ready_to_publish")]
    assert "credential" in item(db, cid)["last_error"] and not graph.posts


def test_calendar_assigns_default_slots_only_to_approved_content_and_never_the_same_video_twice(tmp_path, graph):
    s, db, coord, svc, pid = setup(tmp_path, graph)
    ids = [add_item(db, pid, n) for n in (1, 2, 3)]
    dup = add_item(db, pid, 4, sha="sha1")  # same video bytes as item 1
    for cid in ids + [dup]:
        approve(coord, svc, cid)
    unapproved = add_item(db, pid, 5)
    plan = svc.plan_calendar(3, now=datetime(2026, 11, 2, 9, 0, tzinfo=UTC).timestamp())  # a Monday
    assert [p["id"] for p in plan] == ids  # the duplicate and the unapproved item got no slot (no filler)
    days = [datetime.fromtimestamp(p["scheduled_for"], UTC) for p in plan]
    assert [d.weekday() for d in days] == [1, 3, 5] and all(d.hour == 13 for d in days)
    assert item(db, unapproved)["status"] == "READY_TO_PUBLISH" and item(db, dup)["scheduled_for"] is None
    assert svc.plan_calendar(3, now=days[0].timestamp() - 3600) == []  # nothing left to place


def test_metrics_separate_observed_from_unavailable(tmp_path, graph):
    s, db, coord, svc, pid = setup(tmp_path, graph)
    cid = add_item(db, pid)
    approve(coord, svc, cid)
    svc.schedule(cid, time.time() - 1)
    svc.publish_due()
    got = svc.collect_metrics(cid)
    assert got["views"] == 120.0 and got["saved"] is None
    summary = svc.metrics_summary(cid)
    assert summary["views"] == {"value": 120.0, "source": "instagram_api"}
    assert summary["saved"] == {"value": None, "source": "unavailable"}  # never fabricated, never zero
    with pytest.raises(ValueError):
        svc.collect_metrics(add_item(db, pid, 9))


def test_caption_edits_are_checked_for_claims_and_links(tmp_path):
    s, db, coord, svc, pid = setup(tmp_path)
    cid = add_item(db, pid)
    svc.edit_caption(cid, "A plainer caption.")
    assert item(db, cid)["caption"] == "A plainer caption."
    for bad in ("We guarantee results", "visit https://x.example/now"):
        with pytest.raises(ValueError):
            svc.edit_caption(cid, bad)


def test_api_content_endpoints(tmp_path):
    from fastapi.testclient import TestClient

    from autofactory.api import create_app

    s, db, coord, svc, pid = setup(tmp_path)
    cid = add_item(db, pid)
    with TestClient(create_app(s, start_workers=False), base_url="http://127.0.0.1:8765") as c:
        c.headers["X-Factory-Token"] = s.admin_token()
        assert [i["id"] for i in c.get("/api/content").json()] == [cid]
        assert c.post(f"/api/content/{cid}/schedule", json={"when": 1}).status_code == 409  # not approved
        aid = c.post(f"/api/content/{cid}/request-approval").json()["approval_id"]
        assert c.post(f"/api/approvals/{aid}/approve").status_code == 200
        assert c.post(f"/api/content/{cid}/schedule", json={"when": time.time() - 1}).status_code == 200
        assert c.post("/api/content/run-due").json() == [[cid, "blocked"]]  # no credentials: degraded mode
        assert c.get("/api/content/nope/metrics").status_code in (200, 404)
        assert c.post("/api/content/nope/retry").status_code == 404

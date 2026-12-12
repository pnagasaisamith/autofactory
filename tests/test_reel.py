"""Phase 4: a real demo and a real vertical video, with QC. Uses real Chrome, Windows speech and ffmpeg."""

import json
from pathlib import Path

import pytest

from autofactory.adapters import media
from autofactory.agents import docs, reel, testing
from autofactory.models import DemoAssets, IdeaIn, ReelResult
from helpers import DENTAL, content, drain, fake_run_checks, make_env, stage


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    mp.setattr(testing, "run_checks", fake_run_checks)
    mp.setattr(docs, "run_checks", fake_run_checks)
    try:
        tmp = tmp_path_factory.mktemp("reel")
        s, db, coord, w = make_env(tmp, owner_contact="owner@example.invalid")
        pid = coord.submit_idea(DENTAL)["id"]
        drain(w)
        yield s, db, coord, pid
    finally:
        mp.undo()


def test_pipeline_reaches_reel_and_waits_for_the_next_unbuilt_stage(built):
    s, db, coord, pid = built
    p = coord.get_project(pid)
    assert p["status"] == "AWAITING_NEXT_STAGE"
    for n in ("quality_review", "github_release", "demo", "reel"):
        assert stage(p, n)["display_status"] == "SUCCEEDED", n
    assert stage(p, "social_publish")["display_status"] == "MODULE"


def test_demo_is_real_output_labelled_local_and_tied_to_the_package(built):
    s, db, coord, pid = built
    d = DemoAssets.model_validate(content(coord, pid, "demo"))
    pkg = content(coord, pid, "documentation")
    assert d.label == "local_demo_of_package" and d.package_sha256 == pkg["zip_sha256"]
    assert all(c.status == "passed" for c in d.checks)
    assert Path(d.screenshot_path).is_file() and Path(d.screenshot_path).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert "urgency=high" in d.captured_output  # captured from running the code, not written by hand
    assert "LOCAL DEMO" not in d.captured_output  # the label lives in the picture, not in the data


def test_reel_is_a_valid_vertical_video_that_passes_qc(built):
    s, db, coord, pid = built
    r = ReelResult.model_validate(content(coord, pid, "reel"))
    assert r.status == "READY_TO_PUBLISH" and r.proof_level == "Built"
    pr = r.probe
    assert (pr.width, pr.height) == (1080, 1920) and abs(pr.fps - 30) < 1 and pr.has_audio and pr.black_frames == 0
    assert 12 <= pr.duration_s <= 75 and -32 <= pr.mean_volume_db <= -9
    assert all(c.status == "passed" for c in r.qc)
    # re-probe the file independently of the stored numbers
    again = media.probe_video(Path(r.video_path))
    assert (again.width, again.height, again.has_audio) == (1080, 1920, True)
    srt = Path(r.captions_path).read_text()
    assert all(sc.on_screen.replace("\n", " ") in srt for sc in r.plan.scenes)


def test_voice_is_labelled_as_a_stock_fallback_never_the_owners(built):
    s, db, coord, pid = built
    r = ReelResult.model_validate(content(coord, pid, "reel"))
    assert r.voice["is_owner_voice"] is False and "NOT_CONFIGURED" in r.voice["owner_voice_status"]
    assert r.voice["provider"] == "sapi"


def test_script_claims_are_sourced_verified_and_unexaggerated(built):
    s, db, coord, pid = built
    r = ReelResult.model_validate(content(coord, pid, "reel"))
    text = " ".join(sc.narration for sc in r.plan.scenes).lower() + r.plan.caption.lower()
    assert all(sc.claim_source for sc in r.plan.scenes)
    for banned in reel.BANNED:
        assert banned not in text
    assert "not connected yet" in text and "prototype" in text and "nothing is sent on its own" in text
    assert "41 automated tests" in text  # the only number, and it is the verified test count
    assert r.plan.repo_url is None and "http" not in r.plan.caption  # no URL is invented when nothing was published
    assert "owner@example.invalid" in r.plan.cta  # CTA uses the owner-configured contact only


def test_reel_is_queued_once_as_ready_to_publish_with_a_campaign_ref(built):
    s, db, coord, pid = built
    r = ReelResult.model_validate(content(coord, pid, "reel"))
    items = db.conn().execute("SELECT * FROM content_items").fetchall()
    assert len(items) == 1 and items[0]["id"] == r.content_id and items[0]["status"] == "READY_TO_PUBLISH"
    assert items[0]["campaign_ref"] == r.campaign_ref and items[0]["package_sha256"] == r.package_sha256
    assert json.loads(items[0]["hashtags_json"]) == r.plan.hashtags


def test_exaggerated_script_is_rejected_before_rendering(built):
    s, db, coord, pid = built
    from autofactory.agents import AgentContext, BlockedError

    prior = {k: content(coord, pid, k) for k in ("demo", "documentation", "design", "build_test", "research_prd")}
    idea = IdeaIn(idea="x enquiry bot", problem="We guarantee 100% more sales instantly")
    ctx = AgentContext(pid, idea, s, prior=prior, workspace=s.home / "workspaces" / pid, project_title="t")
    with pytest.raises(BlockedError, match="claims check"):
        reel.run_reel(ctx)


def test_a_demo_whose_output_does_not_match_the_product_blocks_the_reel(built):
    s, db, coord, pid = built
    from autofactory.agents import AgentContext, BlockedError

    prior = {k: content(coord, pid, k) for k in ("demo", "documentation", "design", "build_test", "research_prd")}
    prior["demo"]["checks"][1]["status"] = "failed"
    ctx = AgentContext(pid, DENTAL, s, prior=prior, workspace=s.home / "workspaces" / pid, project_title="t")
    with pytest.raises(BlockedError, match="demo checks"):
        reel.run_reel(ctx)


def test_reel_qc_fails_a_silent_video(tmp_path):
    """The QC probe must notice missing audio: build a silent clip and probe it."""
    ff = media.ffmpeg_exe()
    import subprocess

    clip = tmp_path / "silent.mp4"
    subprocess.run([ff, "-y", "-f", "lavfi", "-i", "color=c=black:s=1080x1920:d=2", "-pix_fmt", "yuv420p", str(clip)], capture_output=True, check=True)
    pr = media.probe_video(clip)
    assert pr.has_audio is False and pr.black_frames >= 1 and (pr.width, pr.height) == (1080, 1920)

"""Reel production (Module I): plan, script, voice, 9:16 render, QC, metadata. Fully automatic, no manual editing.

Every claim in the script is derived from verified artifacts (demo output, test report, design) and carries its
source. A banned-phrase and number check rejects exaggeration. The voice is a stock TTS fallback and is labelled as
such: the owner's authorised voice is not configured, so the result is flagged for the owner before any public use.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import shutil

from ..adapters import media
from ..models import CheckResult, GeneratedBy, ReelPlan, ReelResult, Scene
from . import AgentContext, BlockedError, HandlerResult, Usage
from .demo import parse_demo_output

GEN = GeneratedBy(method="template", provider="template", model=None)
W, H, FPS = 1080, 1920, 30
BANNED = ("guarantee", "100%", "instantly", "10x", "double your", "revenue", "viral", "limited time", "act now", "free trial",
          "customers love", "clients", "testimonial", "best", "#1", "never fail", "zero effort")
HASHTAGS = ["#automation", "#smallbusiness", "#python", "#buildinpublic", "#aiautomation"]
PAD_S = 0.45


def _sentence(s: str, limit: int = 140) -> str:
    s = " ".join(s.split()).rstrip(".!? ")
    return (s[:limit].rstrip() + ".") if s else ""


def build_plan(ctx: AgentContext, rows: list[dict], repo_url: str | None) -> ReelPlan:
    rep, design, pkg = ctx.prior["build_test"], ctx.prior["design"], ctx.prior["documentation"]
    problem = _sentence(ctx.idea.problem or ctx.prior["research_prd"]["problem_statement"])
    cats = {r["category"]: r["urgency"] for r in rows}
    demo_line = f"On sample data, an emergency message is marked {cats['emergency']} urgency and a pricing question is marked {cats['pricing']}."
    unbuilt = [i["name"] for i in design["integration_status"] if i["state"] == "not_implemented"]
    honesty = f"It is a local prototype on sample data, with {rep['tests_run']} automated tests passing."
    if unbuilt:
        honesty += " WhatsApp is not connected yet." if any("WhatsApp" in n for n in unbuilt) else " Live integrations are not connected yet."
    contact = ctx.settings.owner_contact
    cta = "Want something like this for your business? Message me." + (f" {contact}" if contact else "")
    if repo_url:
        cta += " The code is linked in the caption."
    scenes = [
        Scene(id="hook", narration=problem, on_screen=problem, claim_source="owner-stated problem (intake)"),
        Scene(id="solution", narration="This small automation reads each enquiry, sorts it by type and urgency, and drafts a reply.",
              on_screen="Reads each enquiry. Sorts it. Drafts a reply.", claim_source="README 'What it does'; tests.test_service"),
        Scene(id="demo", narration=demo_line, on_screen=demo_line, claim_source="demo transcript (real package output)"),
        Scene(id="safety", narration="Nothing is sent on its own. A person approves every reply.", on_screen="Nothing is sent on its own.\nA person approves every reply.",
              claim_source="examples/response.json: sent=false, requires_human_approval=true"),
        Scene(id="honesty", narration=honesty, on_screen=honesty, claim_source=f"test report ({rep['tests_run']} tests) and design integration_status"),
        Scene(id="cta", narration=cta, on_screen=cta, claim_source="owner-configured contact; no link or number invented"),
    ]
    caption = "Enquiry triage prototype: it sorts each customer enquiry and drafts a reply for a person to approve. Local demo on sample data; live WhatsApp is not connected yet."
    if repo_url:
        caption += f" Code: {repo_url}"
    variants = [
        "Late-night enquiries get missed. This prototype sorts them and drafts a reply for a human to approve. Sample-data demo, not live.",
        "A small automation that classifies customer enquiries and drafts replies. Nothing is sent without approval. Prototype.",
    ]
    checks = []
    text = " ".join(s.narration + " " + s.on_screen for s in scenes) + " " + caption + " " + " ".join(variants)
    low = text.lower()
    hit = [b for b in BANNED if b in low]
    checks.append(CheckResult(name="no_banned_claims", status="failed" if hit else "passed", detail=f"found: {hit}" if hit else "no exaggerated or unverifiable phrases"))
    numbers = set(re.findall(r"\d+", text)) - {str(rep["tests_run"])}
    checks.append(CheckResult(name="numbers_are_verified", status="failed" if numbers else "passed", detail=f"unverified numbers: {sorted(numbers)}" if numbers else "only verified numbers appear"))
    checks.append(CheckResult(name="every_claim_has_a_source", status="passed" if all(s.claim_source for s in scenes) else "failed", detail=f"{len(scenes)} scenes"))
    checks.append(CheckResult(name="no_invented_links", status="passed" if not re.findall(r"https?://", text.replace(repo_url or "\x00", "")) else "failed", detail="links only if a verified release URL exists"))
    _ = pkg
    return ReelPlan(generated_by=GEN, scenes=scenes, caption=caption, caption_variants=variants, hashtags=HASHTAGS, cta=cta, repo_url=repo_url, claims_check=checks)


def frame_html(scene: Scene, index: int, total: int, rows: list[dict] | None) -> str:
    e = html.escape
    body = "<br>".join(e(x) for x in scene.on_screen.split("\n"))
    table = ""
    if scene.id == "demo" and rows:
        trs = "".join(f"<tr><td>{e(r['category'])}</td><td class='u {e(r['urgency'])}'>{e(r['urgency'])}</td>{'<td class=d>duplicate</td>' if r['duplicate'] else '<td></td>'}</tr>" for r in rows[:5])
        table = f"<table>{trs}</table><div class='tag'>REAL OUTPUT · SAMPLE DATA</div>"
    bar = "".join(f"<i class='{'on' if k <= index else ''}'></i>" for k in range(total))
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
html,body{{margin:0;width:{W}px;height:{H}px;background:linear-gradient(160deg,#0f1720,#17283a);color:#f2f6fa;font-family:Segoe UI,Arial,sans-serif;overflow:hidden}}
.wrap{{position:absolute;left:90px;right:90px;top:300px;bottom:420px;display:flex;flex-direction:column;justify-content:center;gap:48px}}
.t{{font-size:78px;line-height:1.18;font-weight:700}}
table{{width:100%;border-collapse:collapse;font-size:52px}} td{{padding:14px 10px;border-bottom:1px solid #2c4156}}
.u{{font-weight:700}} .u.high{{color:#ff7b6b}} .u.normal{{color:#7cc4ff}} .u.low{{color:#9aa9b8}} .d{{color:#f0b429;font-size:40px}}
.tag{{display:inline-block;align-self:flex-start;background:#f0b429;color:#1a1200;padding:8px 22px;border-radius:99px;font-weight:700;font-size:34px}}
.bar{{position:absolute;left:90px;right:90px;top:210px;display:flex;gap:10px}} .bar i{{flex:1;height:8px;border-radius:4px;background:#2c4156}} .bar i.on{{background:#f0b429}}
</style></head><body><div class="bar">{bar}</div><div class="wrap"><div class="t">{body}</div>{table}</div></body></html>"""


def srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def run_reel(ctx: AgentContext) -> HandlerResult:
    demo, pkg_m = ctx.prior["demo"], ctx.prior["documentation"]
    if any(c["status"] != "passed" for c in demo["checks"]):
        raise BlockedError("demo checks did not all pass; no reel is made from an unverified demo")
    if demo["package_sha256"] != pkg_m["zip_sha256"]:
        raise BlockedError("demo was made from a different package version than the one documented")
    rows = parse_demo_output(demo["captured_output"])
    rel = ctx.prior.get("github_release") or {}
    repo_url = rel.get("url") if rel.get("status") == "PUBLISHED" and rel.get("target") == "github" else None
    plan = build_plan(ctx, rows, repo_url)
    if any(c.status != "passed" for c in plan.claims_check):
        raise BlockedError("script failed the claims check: " + "; ".join(c.detail for c in plan.claims_check if c.status != "passed"))

    out = ctx.workspace / "reel"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    segments, srt, t, voice = [], [], 0.0, None
    for i, sc in enumerate(plan.scenes):
        html_p, png, wav, seg = out / f"{sc.id}.html", out / f"{sc.id}.png", out / f"{sc.id}.wav", out / f"seg{i}.mp4"
        html_p.write_text(frame_html(sc, i, len(plan.scenes), rows), encoding="utf-8")
        media.screenshot(html_p, png, W, H, out)
        info = media.synthesize(sc.narration, wav, ctx.settings.tts_provider)
        voice = voice or info
        dur = media.audio_seconds(wav) + PAD_S
        r = media.run_ffmpeg("-loop", "1", "-framerate", str(FPS), "-i", str(png), "-i", str(wav), "-filter_complex", f"[1:a]apad=pad_dur={PAD_S + 1}[a]",
                             "-map", "0:v", "-map", "[a]", "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", str(FPS),
                             "-c:a", "aac", "-ar", "44100", "-ac", "1", str(seg))
        if r.returncode != 0 or not seg.is_file():
            raise RuntimeError("ffmpeg segment failed: " + r.stderr[-300:])
        segments.append(seg)
        srt.append(f"{i + 1}\n{srt_time(t)} --> {srt_time(t + dur - PAD_S)}\n{sc.on_screen.replace(chr(10), ' ')}\n")
        t += dur
        for f in (html_p, wav):
            f.unlink(missing_ok=True)
    lst = out / "list.txt"
    lst.write_text("".join(f"file '{s.name}'\n" for s in segments), encoding="utf-8")
    video = out / "reel.mp4"
    r = media.run_ffmpeg("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(video))
    if r.returncode != 0 or not video.is_file():
        raise RuntimeError("ffmpeg concat failed: " + r.stderr[-300:])
    for s in segments:
        s.unlink(missing_ok=True)
    lst.unlink(missing_ok=True)
    captions = out / "captions.srt"
    captions.write_text("\n".join(srt), encoding="utf-8")
    script = out / "script.json"
    script.write_text(json.dumps({"plan": plan.model_dump(), "voice": voice, "package_sha256": pkg_m["zip_sha256"]}, indent=2), encoding="utf-8")

    probe = media.probe_video(video)
    cap_text = captions.read_text(encoding="utf-8")
    qc = [
        CheckResult(name="resolution_9x16", status="passed" if (probe.width, probe.height) == (W, H) else "failed", detail=f"{probe.width}x{probe.height}"),
        CheckResult(name="frame_rate", status="passed" if abs(probe.fps - FPS) < 1 else "failed", detail=f"{probe.fps} fps"),
        CheckResult(name="duration", status="passed" if 12 <= probe.duration_s <= 75 else "failed", detail=f"{probe.duration_s}s (target 12 to 75)"),
        CheckResult(name="audio_present", status="passed" if probe.has_audio else "failed", detail="audio stream found" if probe.has_audio else "no audio stream"),
        CheckResult(name="audio_level", status="passed" if probe.mean_volume_db is not None and -32 <= probe.mean_volume_db <= -9 else "failed", detail=f"mean {probe.mean_volume_db} dB (target -32 to -9)"),
        CheckResult(name="silence", status="passed" if (probe.silence_ratio or 0) <= 0.45 else "failed", detail=f"silent ratio {probe.silence_ratio}"),
        CheckResult(name="no_black_frames", status="passed" if probe.black_frames == 0 else "failed", detail=f"{probe.black_frames} black segments"),
        CheckResult(name="captions_match_script", status="passed" if all(s.on_screen.replace("\n", " ") in cap_text for s in plan.scenes) else "failed", detail=f"{len(plan.scenes)} scenes in SRT"),
        CheckResult(name="media_present", status="passed" if video.is_file() and probe.size_bytes > 50_000 else "failed", detail=f"{probe.size_bytes} bytes"),
        CheckResult(name="voice_is_labelled", status="passed" if voice and voice["is_owner_voice"] is False else "failed", detail=f"{voice['provider']} / {voice['voice']}; owner voice NOT configured" if voice else "no voice"),
        *plan.claims_check,
    ]
    ok = all(c.status == "passed" for c in qc)
    sha = hashlib.sha256(video.read_bytes()).hexdigest()
    cid = "cnt_" + hashlib.sha256((ctx.project_id + sha).encode()).hexdigest()[:10]
    result = ReelResult(
        generated_by=GEN, status="READY_TO_PUBLISH" if ok else "FAILED_QC", plan=plan, video_path=str(video), video_sha256=sha,
        script_path=str(script), captions_path=str(captions),
        voice={**(voice or {}), "owner_voice_status": "NOT_CONFIGURED: the owner's authorised voice is not set up; a stock voice was used as a fallback and must not be presented as the owner's voice"},
        probe=probe, qc=qc, package_sha256=pkg_m["zip_sha256"], content_id=cid, campaign_ref="c" + sha[:8],
        proof_level="Built" if ok else "Generated",
        escalation=None if ok else "Reel failed QC: " + "; ".join(f"{c.name} ({c.detail})" for c in qc if c.status != "passed"),
    )
    return HandlerResult(result, Usage(provider="heuristic", usd=0.0, estimated=False))

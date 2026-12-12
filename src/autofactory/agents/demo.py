"""Demo generation (Module H): run the real package on synthetic data in the sandbox, capture what it printed,
render that into a screenshot, and tie everything to the exact package version. A demo is labelled a LOCAL demo of
the package; it is never presented as a live customer deployment."""

from __future__ import annotations

import hashlib
import html
import re
import shutil
from pathlib import Path

from .. import sandbox
from ..adapters import media
from ..models import CheckResult, DemoAssets, GeneratedBy
from ..redact import redact_text
from . import AgentContext, BlockedError, HandlerResult, Usage
from .generation import package_dir
from .testing import _fresh_copy

GEN = GeneratedBy(method="template", provider="template", model=None)
LINE = re.compile(r"^(enq_[0-9a-f]+)\s+(\w+)\s+urgency=(\w+)\s+duplicate=(True|False)$")
SAFE_EMAIL_DOMAINS = (".example.com", ".example.org", ".example.net", ".invalid", "@example.com", "@example.org", "@example.net")


def parse_demo_output(text: str) -> list[dict]:
    rows = []
    for ln in text.splitlines():
        m = LINE.match(ln.strip())
        if m:
            rows.append({"id": m[1], "category": m[2], "urgency": m[3], "duplicate": m[4] == "True"})
    return rows


def demo_html(title: str, request_json: str, response_json: str, lines: list[str]) -> str:
    e = html.escape
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
body{{margin:0;background:#0f1720;color:#e8eef5;font:20px/1.45 Segoe UI,Arial,sans-serif;padding:40px;width:1120px}}
h1{{font-size:34px;margin:0 0 6px}} .tag{{display:inline-block;background:#f0b429;color:#1a1200;padding:3px 12px;border-radius:99px;font-weight:700;font-size:16px}}
h2{{font-size:17px;text-transform:uppercase;letter-spacing:.08em;color:#8fa3b8;margin:26px 0 8px}}
pre{{background:#0a1118;border:1px solid #243242;border-radius:10px;padding:16px;font:17px/1.4 Consolas,monospace;white-space:pre-wrap;margin:0}}
</style></head><body>
<h1>{e(title)}</h1><span class="tag">LOCAL DEMO &middot; SAMPLE DATA &middot; NOT A LIVE DEPLOYMENT</span>
<h2>Request (examples/request.json)</h2><pre>{e(request_json)}</pre>
<h2>Real response (produced by running the package)</h2><pre>{e(response_json)}</pre>
<h2>python demo.py (real output)</h2><pre>{e(chr(10).join(lines))}</pre>
</body></html>"""


def run_demo(ctx: AgentContext) -> HandlerResult:
    pkg_m, rep = ctx.prior["documentation"], ctx.prior["build_test"]
    pkg = package_dir(ctx)
    zp = Path(pkg_m["zip_path"])
    if not zp.is_file() or hashlib.sha256(zp.read_bytes()).hexdigest() != pkg_m["zip_sha256"]:
        raise BlockedError("package on disk does not match the tested package; refusing to demo it")
    if rep["status"] != "passed":
        raise BlockedError("tests did not pass; a demo is only made from a verified automation")

    out_dir = ctx.workspace / "demo"
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True)
    run_dir = _fresh_copy(pkg, ctx.workspace)
    try:
        r = sandbox.run_python(["demo.py"], run_dir, timeout_s=60)
        code = ("import json; from leadflow.service import EnquiryService; "
                "print(json.dumps(EnquiryService().handle(json.load(open('examples/request.json'))), indent=2))")
        r2 = sandbox.run_python(["-c", code], run_dir, timeout_s=60)
        request_json = (run_dir / "examples" / "request.json").read_text(encoding="utf-8")
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)
    if r.returncode != 0 or r2.returncode != 0:
        raise RuntimeError("demo run failed: " + (r.stderr or r2.stderr)[-300:])

    lines = [ln for ln in r.stdout.strip().splitlines() if ln.strip()]
    rows = parse_demo_output(r.stdout)
    response = r2.stdout.strip()
    transcript = out_dir / "transcript.txt"
    transcript.write_text("$ python demo.py\n" + r.stdout + "\n$ (service.handle on examples/request.json)\n" + response + "\n", encoding="utf-8")

    page = out_dir / "demo.html"
    page.write_text(demo_html(ctx.project_title or "Automation demo", request_json, response, lines), encoding="utf-8")
    shot = out_dir / "demo.png"
    media.screenshot(page, shot, 1200, 1500, out_dir)
    page.unlink()  # the PNG is the asset; the HTML was only a render step

    cats = {x["category"]: x["urgency"] for x in rows}
    emails = re.findall(r"[\w.+-]+@[\w.-]+", transcript.read_text(encoding="utf-8"))
    checks = [
        CheckResult(name="output_parsed", status="passed" if len(rows) >= 4 else "failed", detail=f"{len(rows)} result lines parsed from the real output"),
        CheckResult(name="matches_product_behaviour",
                    status="passed" if cats.get("emergency") == "high" and cats.get("pricing") == "normal" and any(x["duplicate"] for x in rows) else "failed",
                    detail=f"categories seen: {cats}; duplicate detected: {any(x['duplicate'] for x in rows)}"),
        CheckResult(name="never_sent", status="passed" if '"sent": false' in response and '"requires_human_approval": true' in response else "failed",
                    detail="response shows sent=false and requires_human_approval=true"),
        CheckResult(name="no_secrets", status="passed" if redact_text(transcript.read_text(encoding="utf-8"))[1] == 0 else "failed", detail="transcript scanned"),
        CheckResult(name="synthetic_data_only", status="passed" if all(e.lower().endswith(SAFE_EMAIL_DOMAINS) or "***" in e for e in emails) else "failed",
                    detail="only reserved example domains appear"),
        CheckResult(name="screenshot_rendered", status="passed" if shot.is_file() and shot.stat().st_size > 5000 else "failed", detail=f"{shot.stat().st_size} bytes"),
    ]
    assets = DemoAssets(
        generated_by=GEN, label="local_demo_of_package",
        scenario="Run the package on six synthetic enquiries: classification, urgency, duplicate detection and one invalid payload.",
        captured_output=r.stdout, transcript_path=str(transcript), screenshot_path=str(shot),
        screenshot_sha256=hashlib.sha256(shot.read_bytes()).hexdigest(), package_sha256=pkg_m["zip_sha256"], checks=checks,
    )
    return HandlerResult(assets, Usage(provider="heuristic", usd=0.0, estimated=False))

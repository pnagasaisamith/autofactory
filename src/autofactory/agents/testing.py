"""Build/test gate with bounded self-repair.

Every check runs against a throw-away copy of the package inside the sandbox. On failure the repairer gets a
concise failure report; after a repair the WHOLE suite re-runs (regression). Rounds are capped; unresolved
failures escalate (job BLOCKED with the report saved) instead of looping.

The repairer here is "restore the implicated files from the clean template". It fixes faults introduced at
generation time; it cannot invent fixes for novel bugs (LLM repair is not built).
"""

from __future__ import annotations

import ast
import re
import shutil
import sys
import uuid
from pathlib import Path

from .. import sandbox, templates
from ..models import (
    CheckResult,
    CriterionResult,
    GeneratedBy,
    RepairRound,
    TestReport,
)
from ..redact import redact_text
from . import AgentContext, BlockedError, HandlerResult, Usage
from .generation import package_dir

GEN = GeneratedBy(method="template", provider="template", model=None)
MIN_TESTS = 10  # a suite that runs almost nothing must not count as a pass
BANNED_IMPORTS_SRC = {"subprocess", "ctypes", "pickle", "marshal", "socket", "smtplib", "ftplib", "telnetlib", "requests", "httpx", "aiohttp", "urllib.request", "http.client", "multiprocessing"}
BANNED_CALLS = {"eval", "exec", "compile", "__import__", "os.system", "os.popen", "os.execv", "os.spawnl"}

SYNTAX_CHECK = (
    "import pathlib, sys\n"
    "bad = 0\n"
    "for p in pathlib.Path('.').rglob('*.py'):\n"
    "    if '.sandbox_tmp' in p.parts: continue\n"
    "    try: compile(p.read_text(encoding='utf-8'), str(p), 'exec')\n"
    "    except SyntaxError as e: print('SYNTAX', p, e); bad += 1\n"
    "sys.exit(1 if bad else 0)\n"
)


def _fresh_copy(pkg: Path, ws: Path) -> Path:
    run_dir = ws / "sandbox" / uuid.uuid4().hex[:8]
    shutil.copytree(pkg, run_dir, ignore=shutil.ignore_patterns("__pycache__", ".sandbox_tmp"))
    return run_dir


def _stdlib_modules() -> set[str]:
    return set(sys.stdlib_module_names)


def static_scan(pkg: Path) -> tuple[CheckResult, CheckResult]:
    """Safety scan (banned imports/calls in shipped code) and dependency check (stdlib + leadflow only)."""
    problems, deps = [], []
    stdlib = _stdlib_modules()
    local = {p.name for p in pkg.iterdir() if p.is_dir() or p.suffix == ".py"} | {p.stem for p in pkg.glob("*.py")}
    for f in sorted(pkg.rglob("*.py")):
        rel = f.relative_to(pkg).as_posix()
        is_test = rel.startswith("tests/")
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except SyntaxError:
            continue  # reported by the syntax check
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for n in names:
                top = n.split(".")[0]
                if top not in stdlib and top not in local:
                    deps.append(f"{rel}: third-party import '{n}'")
                if not is_test and any(n == b or n.startswith(b + ".") for b in BANNED_IMPORTS_SRC):
                    problems.append(f"{rel}: banned import '{n}'")
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else (f"{fn.value.id}.{fn.attr}" if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) else "")
                if name in BANNED_CALLS and not is_test:
                    problems.append(f"{rel}: banned call '{name}()'")
    safety = CheckResult(name="static_safety_scan", status="failed" if problems else "passed", detail="; ".join(problems[:8]) or "no banned imports or calls in shipped code")
    dep = CheckResult(name="dependency_check", status="failed" if deps else "passed", detail="; ".join(deps[:8]) or "standard library only; no third-party dependencies")
    return safety, dep


def secret_scan(pkg: Path) -> CheckResult:
    hits = []
    for f in sorted(pkg.rglob("*")):
        if f.is_file() and f.suffix in {".py", ".md", ".json", ".jsonl", ".txt", ".example", ""} and "__pycache__" not in f.parts:
            try:
                n = redact_text(f.read_text(encoding="utf-8"))[1]
            except UnicodeDecodeError:
                continue
            if n:
                hits.append(f"{f.relative_to(pkg).as_posix()} ({n})")
    return CheckResult(name="secret_scan", status="failed" if hits else "passed", detail=("secret-like strings in: " + ", ".join(hits)) if hits else "no secret-like strings found")


def run_unittests(run_dir: Path) -> tuple[CheckResult, int, list[str], dict[str, tuple[int, int]], dict]:
    """Returns (check, tests_run, failing_test_ids, per_module (run, bad), sandbox limits)."""
    r = sandbox.run_python(["-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"], run_dir, timeout_s=180)
    out = r.stderr + "\n" + r.stdout
    m = re.search(r"^Ran (\d+) tests?", out, re.M)
    ran = int(m.group(1)) if m else 0
    per: dict[str, list[int]] = {}
    for mod, res in re.findall(r"^\S+ \((tests\.\w+)\.\w+\.\w+\)(?:.*)\.\.\. (ok|FAIL|ERROR)", out, re.M):
        c = per.setdefault(mod, [0, 0])
        c[0] += 1
        c[1] += res != "ok"
    failing = re.findall(r"^(?:FAIL|ERROR): (\S+ \(tests\.[\w.]+\))", out, re.M)
    if r.timed_out:
        status, detail = "failed", f"timed out after {r.limits['timeout_s']}s"
    elif r.returncode == 0 and ran >= MIN_TESTS:
        status, detail = "passed", f"{ran} tests passed"
    elif r.returncode == 0:
        status, detail = "failed", f"only {ran} tests ran (minimum {MIN_TESTS}); a near-empty suite is not a pass"
    else:
        status, detail = "failed", f"{len(failing)} failing: " + "; ".join(failing[:6])
    return CheckResult(name="unit_tests", status=status, detail=detail), ran, failing, {k: (v[0], v[1]) for k, v in per.items()}, r.limits


def run_checks(pkg: Path, ws: Path) -> dict:
    """One full pass of every check on a fresh sandbox copy."""
    run_dir = _fresh_copy(pkg, ws)
    try:
        checks: list[CheckResult] = []
        syn = sandbox.run_python(["-c", SYNTAX_CHECK], run_dir, timeout_s=60)
        checks.append(CheckResult(name="syntax", status="passed" if syn.returncode == 0 else "failed", detail=(syn.stdout.strip() or "all files compile")[:300]))
        lint = sandbox.run_python(["-m", "ruff", "check", "--no-cache", "--select", "E9,F", "."], run_dir, timeout_s=60)
        if "No module named ruff" in lint.stderr:
            checks.append(CheckResult(name="lint", status="skipped", detail="ruff is not installed in the interpreter"))
        else:
            checks.append(CheckResult(name="lint", status="passed" if lint.returncode == 0 else "failed", detail=(lint.stdout.strip().splitlines() or ["ruff: no errors"])[-1][:300]))
        checks.append(CheckResult(name="type_check", status="not_run", detail="no type checker configured for generated packages"))
        unit, ran, failing, per_module, limits = run_unittests(run_dir)
        checks.append(unit)
        checks += list(static_scan(pkg))
        checks.append(secret_scan(pkg))
        smoke = sandbox.run_python(["demo.py"], run_dir, timeout_s=60)
        ok = smoke.returncode == 0 and "appointment" in smoke.stdout and "duplicate=True" in smoke.stdout and "rejected:" in smoke.stdout
        checks.append(CheckResult(name="smoke_demo", status="passed" if ok else "failed", detail="demo.py ran the sample enquiries" if ok else (smoke.stderr or smoke.stdout)[-300:]))
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)
    return {"checks": checks, "ran": ran, "failing": failing, "per_module": per_module, "limits": limits}


def passed(result: dict) -> bool:
    return all(c.status in ("passed", "skipped", "not_run") for c in result["checks"]) and result["ran"] >= MIN_TESTS


def failure_summary(result: dict) -> str:
    return "; ".join(f"{c.name}: {c.detail}" for c in result["checks"] if c.status == "failed")[:800]


def failing_modules(result: dict) -> list[str]:
    mods = {m for m, (_, bad) in result["per_module"].items() if bad}
    return sorted(mods)


def repair(tpl: templates.Template, pkg: Path, result: dict) -> tuple[str, list[str]]:
    """Restore the files implicated by the failing test modules from the clean template."""
    implicated: list[str] = []
    for mod in failing_modules(result):
        implicated += list(tpl.test_to_source.get(mod, ()))
    implicated = sorted(set(implicated))
    if not implicated:
        return "no files could be implicated by the failures; no repair attempted", []
    changed = tpl.clean_copy_of(implicated, pkg)
    if not changed:
        return f"implicated files already match the clean template ({', '.join(implicated)}); no repair available", []
    return "restored from clean template: " + ", ".join(changed), changed


def acceptance(criteria: list[dict], result: dict, design: dict) -> list[CriterionResult]:
    per = result["per_module"]
    chk = {c.name: c for c in result["checks"]}

    def mod_ok(*mods):
        return all(m in per and per[m][0] > 0 and per[m][1] == 0 for m in mods)

    def count(*mods):
        return sum(per.get(m, (0, 0))[0] for m in mods)

    out = []
    for c in criteria:
        cid, st = c["id"], c["statement"]
        if cid == "AC1":
            ok = mod_ok("tests.test_service")
            res = ("passed" if ok else "failed", f"tests.test_service ({count('tests.test_service')} tests)")
        elif cid == "AC2":
            ok = mod_ok("tests.test_validation", "tests.test_server")
            res = ("passed" if ok else "failed", f"tests.test_validation + tests.test_server ({count('tests.test_validation', 'tests.test_server')} tests, includes HTTP 422 path)")
        elif cid == "AC3":
            ok = mod_ok("tests.test_logging") and chk["secret_scan"].status == "passed"
            res = ("passed" if ok else "failed", "tests.test_logging plus repository secret scan")
        elif cid == "AC4":
            states = {i["state"] for i in design["integration_status"]}
            ok = states <= {"not_implemented", "blocked"}  # nothing is claimed beyond what exists
            res = ("passed" if ok else "failed", "integration states in the design: " + (", ".join(sorted(states)) or "none") + "; none claimed live")
        elif cid == "AC5":
            res = ("blocked", "No WhatsApp webhook exists in this package (blocked on credentials). Duplicate-submission idempotency over HTTP is tested (tests.test_service, tests.test_server), which is weaker than the criterion.")
        else:
            res = ("not_verified", "no automated check is mapped to this criterion")
        out.append(CriterionResult(criterion_id=cid, statement=st, status=res[0], evidence=res[1]))
    return out


def run_build_test(ctx: AgentContext) -> HandlerResult:
    design = ctx.prior["design"]
    manifest = ctx.prior["generation"]
    tpl = templates.REGISTRY.get(design["template_id"])
    pkg = package_dir(ctx)
    if tpl is None or not pkg.is_dir():
        raise BlockedError("generated package is missing; re-run the generation stage")
    max_repairs = ctx.settings.max_repairs
    rounds: list[RepairRound] = []
    result = run_checks(pkg, ctx.workspace)
    for n in range(1, max_repairs + 1):
        if passed(result):
            break
        summary = failure_summary(result)
        action, changed = repair(tpl, pkg, result)
        rounds.append(RepairRound(round=n, failure_summary=summary, action=action, files_changed=changed))
        if not changed:
            break
        result = run_checks(pkg, ctx.workspace)  # regression: the whole suite again, not just the failing test
    ok = passed(result)
    escalation = None
    if not ok:
        escalation = (
            f"Checks still failing after {len(rounds)} repair attempt(s) (limit {max_repairs}): {failure_summary(result)}. "
            "Needs a human or an LLM repair provider; the generated package is left in the workspace for inspection."
        )
    report = TestReport(
        generated_by=GEN,
        status="passed" if ok else "failed_escalated",
        proof_level="Tested locally" if ok else "Generated",
        sandbox=result["limits"],
        checks=result["checks"],
        tests_run=result["ran"],
        tests_failed=sum(bad for _, bad in result["per_module"].values()),
        repair_rounds=rounds,
        max_repairs=max_repairs,
        acceptance=acceptance(ctx.prior["research_prd"]["acceptance_criteria"], result, design),
        escalation=escalation,
        fault_injected=manifest.get("fault_injected"),
    )
    return HandlerResult(report, Usage(provider="heuristic", usd=0.0, estimated=False))

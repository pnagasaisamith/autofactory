"""Sandbox behaviour: scrubbed env, timeout kill, memory cap, process cap, output capture."""

import os
import sys

import pytest

from autofactory.sandbox import run_python

pytestmark = pytest.mark.skipif(os.name != "nt", reason="limits are verified on the Windows job-object path")


def run(tmp_path, code, **kw):
    (tmp_path / "t.py").write_text(code, encoding="utf-8")
    return run_python(["t.py"], tmp_path, **kw)


def test_runs_and_captures_output(tmp_path):
    r = run(tmp_path, "print('hello'); import sys; sys.exit(3)")
    assert r.returncode == 3 and "hello" in r.stdout and not r.timed_out
    assert r.limits["mechanism"] == "windows-job-object"


def test_environment_is_scrubbed(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORY_ANTHROPIC_API_KEY", "should-not-leak")
    monkeypatch.setenv("GITHUB_TOKEN", "should-not-leak")
    r = run(tmp_path, "import os; print(sorted(os.environ))")
    assert "should-not-leak" not in r.stdout and "KEY" not in r.stdout and "TOKEN" not in r.stdout


def test_timeout_kills_the_process_tree(tmp_path):
    code = "import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\ntime.sleep(60)\n"
    r = run(tmp_path, code, timeout_s=2)
    assert r.timed_out and r.returncode is None and r.seconds < 15


def test_memory_cap_stops_runaway_allocation(tmp_path):
    r = run(tmp_path, "x = bytearray(900 * 1024 * 1024)\nprint('allocated')", memory_mb=200)
    assert "allocated" not in r.stdout and r.returncode != 0


def test_process_cap_blocks_fork_bomb_style_spawning(tmp_path):
    code = (
        "import subprocess, sys\nn = 0\n"
        "for _ in range(30):\n"
        "    try:\n        subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)']); n += 1\n"
        "    except OSError:\n        break\nprint('spawned', n)\n"
    )
    r = run(tmp_path, code, max_processes=4, timeout_s=30)
    spawned = int(r.stdout.split()[-1]) if "spawned" in r.stdout else 0
    assert spawned < 30


def test_uses_the_current_interpreter_in_isolated_mode(tmp_path):
    r = run(tmp_path, "import sys; print(sys.flags.ignore_environment, sys.flags.no_user_site, sys.flags.dont_write_bytecode)")
    assert r.stdout.split() == ["1", "1", "1"] and sys.executable

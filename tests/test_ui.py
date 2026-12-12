"""The UI is a single static page; a syntax slip there silently breaks the whole control centre."""

import re
import shutil
import subprocess

import pytest

from autofactory.api import UI_FILE


def test_ui_script_has_valid_syntax(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    html = UI_FILE.read_text(encoding="utf-8")
    js = re.search(r"<script>(.*)</script>", html, re.S).group(1)
    f = tmp_path / "ui.js"
    f.write_text(js, encoding="utf-8")
    r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_form_cannot_fall_back_to_native_get_submission():
    """If JS fails, a native GET would put the owner's idea text into the URL."""
    html = UI_FILE.read_text(encoding="utf-8")
    form = re.search(r'<form id="form"[^>]*>', html).group(0)
    assert 'method="post"' in form and "return false" in form

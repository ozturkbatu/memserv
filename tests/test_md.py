"""Markdown viewer renderer: formatting plus hostile-input checks, run with node when it is installed."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_markdown_renderer_formats_and_blocks_active_content():
    r = subprocess.run(["node", str(ROOT / "md_cases.js")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.realvault
@pytest.mark.skipif(shutil.which("node") is None or not os.environ.get("MEMSERV_REAL_VAULT"), reason="needs node and a real vault copy")
def test_markdown_renderer_on_every_real_note():
    r = subprocess.run(["node", str(ROOT / "md_cases.js"), os.environ["MEMSERV_REAL_VAULT"]], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr

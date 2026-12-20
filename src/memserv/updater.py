"""Self-update: how far behind `origin/main` the local git checkout is, and pulling + reinstalling it.
Needs MEMSERV_SOURCE (the git clone `memserv init` was run from) and MEMSERV_PYTHON (the interpreter that
installed it), both written to memserv.env by `memserv init` when it is run from inside that clone."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def _run(args: list[str], cwd: Path | None = None, timeout: int = 60):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)


def _pip_reinstall(python: str, src: Path):
    """Split out so a test can stub it without actually reinstalling the running interpreter's own package."""
    return _run([python, "-m", "pip", "install", "--quiet", "--force-reinstall", "--no-deps", str(src)], timeout=300)


def source_dir() -> Path | None:
    raw = os.environ.get("MEMSERV_SOURCE", "").strip()
    if not raw:
        return None
    p = Path(raw).expanduser()
    return p if (p / ".git").is_dir() else None


def check() -> dict:
    """How many commits behind origin/main the local checkout is. Does not change anything."""
    src = source_dir()
    if src is None:
        return {"checked": False, "reason": "no source checkout configured (MEMSERV_SOURCE); "
                                             "set it in memserv.env, pointing at the git clone"}
    fetch = _run(["git", "fetch", "--quiet", "origin"], cwd=src, timeout=30)
    if fetch.returncode != 0:
        return {"checked": False, "reason": (fetch.stderr or "git fetch failed")[:200]}
    count = _run(["git", "rev-list", "--count", "HEAD..origin/main"], cwd=src)
    if count.returncode != 0:
        return {"checked": False, "reason": (count.stderr or "git rev-list failed")[:200]}
    behind = int(count.stdout.strip() or 0)
    return {"checked": True, "behind": behind, "source": str(src)}


def apply() -> dict:
    """Pull the latest commit and reinstall the package in place. Does not restart the running service:
    that needs a privileged command (systemctl/launchctl) this process may not have, so the result tells
    the admin exactly what to run."""
    src = source_dir()
    if src is None:
        return {"updated": False, "reason": "no source checkout configured (MEMSERV_SOURCE)"}
    python = os.environ.get("MEMSERV_PYTHON", "").strip()
    if not python:
        return {"updated": False, "reason": "no interpreter configured (MEMSERV_PYTHON)"}
    pull = _run(["git", "pull", "--ff-only", "origin", "main"], cwd=src, timeout=120)
    if pull.returncode != 0:
        return {"updated": False, "reason": (pull.stderr or "git pull failed")[:300]}
    install = _pip_reinstall(python, src)
    if install.returncode != 0:
        return {"updated": False, "reason": (install.stderr or "reinstall failed")[:300]}
    if sys.platform.startswith("linux"):
        # -n: fail at once if this needs a password, rather than hang (there is no terminal to type one into
        # when this runs unattended over the ops endpoint). Only works if the admin granted a scoped
        # NOPASSWD rule for exactly this command, e.g. during `memserv init`'s managed-service consent step.
        # --no-block: return as soon as systemd accepts the job, not once it completes. A blocking restart
        # would make systemd tear down this very process while it waits for its own command to return, so
        # the exit code it would read back is never trustworthy either way - accepted is all this can honestly
        # confirm; whether it actually came back up is for whoever calls this to find out by other means
        # (e.g. polling /v1/health), not something this call can see from inside the process being replaced.
        restart = _run(["sudo", "-n", "systemctl", "--no-block", "restart", "memserv"], timeout=30)
        if restart.returncode == 0:
            return {"updated": True, "restart_needed": False, "restart_requested": True}
    return {"updated": True, "restart_needed": True,
            "restart_hint": "Restart the memserv service for this to take effect: "
                            "`sudo systemctl restart memserv` (Linux) or restart the launchd job (macOS)."}

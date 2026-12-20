import subprocess
from types import SimpleNamespace

import pytest

from memserv import updater
from memserv.auth import LOCAL_ADMIN, Principal
from memserv.write import WriteError


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin"})


@pytest.fixture
def repos(tmp_path):
    """An `origin` repo and a `source` clone of it, both on main, so updater can fetch/pull between them."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git("init", "-q", "-b", "main", cwd=origin)
    (origin / "pyproject.toml").write_text('[project]\nname = "memserv"\n')
    _git("add", "-A", cwd=origin)
    _git("commit", "-q", "-m", "init", cwd=origin)
    source = tmp_path / "source"
    _git("clone", "-q", str(origin), str(source), cwd=tmp_path)
    _git("branch", "-q", "--set-upstream-to=origin/main", "main", cwd=source)
    return origin, source


def test_source_dir_requires_git_checkout(tmp_path, monkeypatch):
    monkeypatch.delenv("MEMSERV_SOURCE", raising=False)
    assert updater.source_dir() is None
    monkeypatch.setenv("MEMSERV_SOURCE", str(tmp_path))  # exists, but not a git checkout
    assert updater.source_dir() is None


def test_check_reports_zero_then_commits_behind(repos, monkeypatch):
    origin, source = repos
    monkeypatch.setenv("MEMSERV_SOURCE", str(source))
    res = updater.check()
    assert res == {"checked": True, "behind": 0, "source": str(source)}
    (origin / "new.txt").write_text("x")
    _git("add", "-A", cwd=origin)
    _git("commit", "-q", "-m", "second", cwd=origin)
    res = updater.check()
    assert res["checked"] is True and res["behind"] == 1


def test_check_without_source_configured(monkeypatch):
    monkeypatch.delenv("MEMSERV_SOURCE", raising=False)
    res = updater.check()
    assert res["checked"] is False


def test_apply_pulls_and_reinstalls(repos, monkeypatch):
    origin, source = repos
    monkeypatch.setenv("MEMSERV_SOURCE", str(source))
    monkeypatch.setenv("MEMSERV_PYTHON", "/usr/bin/python3")
    monkeypatch.setattr(updater, "_pip_reinstall", lambda python, src: SimpleNamespace(returncode=0, stderr=""))
    (origin / "new.txt").write_text("x")
    _git("add", "-A", cwd=origin)
    _git("commit", "-q", "-m", "second", cwd=origin)
    res = updater.apply()
    assert res["updated"] is True and res["restart_needed"] is True
    assert (source / "new.txt").exists()


def test_apply_reports_reinstall_failure(repos, monkeypatch):
    origin, source = repos
    monkeypatch.setenv("MEMSERV_SOURCE", str(source))
    monkeypatch.setenv("MEMSERV_PYTHON", "/usr/bin/python3")
    monkeypatch.setattr(updater, "_pip_reinstall", lambda python, src: SimpleNamespace(returncode=1, stderr="boom"))
    res = updater.apply()
    assert res["updated"] is False and "boom" in res["reason"]


def test_service_check_and_apply_update_require_admin(svc, monkeypatch):
    agent = Principal("codex", write=("**",))
    with pytest.raises(WriteError) as e:
        svc.check_update(agent)
    assert e.value.code == 403
    with pytest.raises(WriteError):
        svc.apply_update(agent)
    monkeypatch.delenv("MEMSERV_SOURCE", raising=False)
    assert svc.check_update(LOCAL_ADMIN) == {"checked": False,
                                             "reason": "no source checkout configured (MEMSERV_SOURCE); "
                                                       "set it in memserv.env, pointing at the git clone"}


def test_apply_restarts_itself_on_linux_when_sudo_allows_it(repos, monkeypatch):
    origin, source = repos
    monkeypatch.setenv("MEMSERV_SOURCE", str(source))
    monkeypatch.setenv("MEMSERV_PYTHON", "/usr/bin/python3")
    monkeypatch.setattr(updater, "_pip_reinstall", lambda python, src: SimpleNamespace(returncode=0, stderr=""))
    monkeypatch.setattr(updater.sys, "platform", "linux")
    calls = []

    def fake_run(args, cwd=None, timeout=60):
        calls.append(args)
        if args[:2] == ["sudo", "-n"]:
            return SimpleNamespace(returncode=0, stderr="")
        return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    monkeypatch.setattr(updater, "_run", fake_run)
    (origin / "new.txt").write_text("x")
    _git("add", "-A", cwd=origin)
    _git("commit", "-q", "-m", "second", cwd=origin)
    res = updater.apply()
    assert res == {"updated": True, "restart_needed": False, "restart_requested": True}
    assert ["sudo", "-n", "systemctl", "--no-block", "restart", "memserv"] in calls


def test_apply_falls_back_to_a_hint_when_sudo_is_not_granted(repos, monkeypatch):
    origin, source = repos
    monkeypatch.setenv("MEMSERV_SOURCE", str(source))
    monkeypatch.setenv("MEMSERV_PYTHON", "/usr/bin/python3")
    monkeypatch.setattr(updater, "_pip_reinstall", lambda python, src: SimpleNamespace(returncode=0, stderr=""))
    monkeypatch.setattr(updater.sys, "platform", "linux")

    def fake_run(args, cwd=None, timeout=60):
        if args[:2] == ["sudo", "-n"]:
            return SimpleNamespace(returncode=1, stderr="sudo: a password is required")
        return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    monkeypatch.setattr(updater, "_run", fake_run)
    (origin / "new.txt").write_text("x")
    _git("add", "-A", cwd=origin)
    _git("commit", "-q", "-m", "second", cwd=origin)
    res = updater.apply()
    assert res["updated"] is True and res["restart_needed"] is True and "restart_hint" in res

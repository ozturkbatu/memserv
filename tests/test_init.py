import shutil
import stat

from memserv import init as init_mod

PH = "green kettle 77 morning"
TOKEN = "eyJ" + "a" * 60


def answers(items):
    it = iter(items)
    return (lambda p="": next(it)), (lambda p="": next(it))


class Rec:
    def __init__(self):
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        return type("R", (), {"returncode": 0})()


def test_init_makes_instance_admin_and_waits_for_a_yes_before_the_tunnel(tmp_path, monkeypatch):
    for k in ("MEMSERV_VAULT", "MEMSERV_STATE", "MEMSERV_PORT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(shutil, "which", lambda n: "/usr/bin/" + n)
    ask, secret = answers([str(tmp_path / "d"), "Acme GmbH", "47650", "memory.acme.de", TOKEN,      # where, port, host, token
                           "Mia Acme", "mia@acme.test", PH, PH,                         # first admin
                           "",                                                          # support account: skip
                           "",                                                          # managed-service interest: skip
                           "no"])                                                       # tunnel: not now
    out, rec = [], Rec()
    assert init_mod.run(ask, secret, out.append, run_cmd=rec) == 0
    d = tmp_path / "d"
    env = (d / "memserv.env").read_text()
    assert "MEMSERV_PUBLIC_URL=https://memory.acme.de" in env and "MEMSERV_BIND=127.0.0.1" in env
    assert TOKEN not in env and TOKEN not in "\n".join(out) and PH not in "\n".join(out)   # secrets never stored or echoed
    assert stat.S_IMODE((d / "memserv.env").stat().st_mode) == 0o600
    pol = (d / "state" / "policy.toml").read_text()
    assert "pii_guard = true" in pol and 'businesses = ["acme-gmbh"]' in pol
    assert not any(c[:2] == ["cloudflared", "service"] for c in rec.calls)                   # nothing public without a yes
    assert "https://memory.acme.de/mcp" in "\n".join(out)
    from memserv.service import MemoryService, Settings
    svc = MemoryService(Settings.from_env())
    assert svc.tokens.verify_login("mia@acme.test", PH) == "Mia Acme" and svc.tokens.role_of("Mia Acme") == "admin"
    assert svc.tokens.find_person(init_mod.SUPPORT_EMAIL) is None       # skipped: no support account created


def test_env_text_includes_source_only_when_given(tmp_path):
    import sys
    without = init_mod.env_text(tmp_path, 47600, "")
    assert "MEMSERV_SOURCE" not in without and "MEMSERV_PYTHON" not in without
    with_source = init_mod.env_text(tmp_path, 47600, "", source=tmp_path / "clone")
    assert f"MEMSERV_SOURCE={tmp_path / 'clone'}" in with_source
    assert f"MEMSERV_PYTHON={sys.executable}" in with_source


def test_detect_source_checkout_needs_git_and_pyproject_name(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert init_mod._detect_source_checkout() is None
    (tmp_path / ".git").mkdir()
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "something-else"\n')
    assert init_mod._detect_source_checkout() is None
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "memserv"\n')
    assert init_mod._detect_source_checkout() == tmp_path


def test_init_records_source_checkout_when_run_from_one(tmp_path, monkeypatch):
    for k in ("MEMSERV_VAULT", "MEMSERV_STATE", "MEMSERV_PORT"):
        monkeypatch.delenv(k, raising=False)
    clone = tmp_path / "clone"
    clone.mkdir()
    (clone / ".git").mkdir()
    (clone / "pyproject.toml").write_text('[project]\nname = "memserv"\n')
    monkeypatch.chdir(clone)
    ask, secret = answers([str(tmp_path / "d9"), "Acme GmbH", "47656", "", "Mia", "mia@acme.test", PH, PH, "", ""])
    assert init_mod.run(ask, secret, lambda *_: None) == 0
    env = (tmp_path / "d9" / "memserv.env").read_text()
    assert f"MEMSERV_SOURCE={clone}" in env


def test_init_runs_cloudflared_only_after_yes_and_rejects_bad_input(tmp_path, monkeypatch):
    for k in ("MEMSERV_VAULT", "MEMSERV_STATE", "MEMSERV_PORT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(shutil, "which", lambda n: "/usr/bin/" + n)
    ask, secret = answers([str(tmp_path / "d2"), "Acme GmbH", "47651", "memory.acme.de", TOKEN, "Mia", "mia@acme.test", PH, PH, "", "", "yes"])
    rec = Rec()
    assert init_mod.run(ask, secret, lambda *_: None, run_cmd=rec) == 0
    assert ["cloudflared", "service", "install", TOKEN] in rec.calls
    ask, secret = answers([str(tmp_path / "d3"), "Acme GmbH", "80"])
    assert init_mod.run(ask, secret, lambda *_: None, run_cmd=rec) == 1                      # privileged port refused
    ask, secret = answers([str(tmp_path / "d3"), "Acme GmbH", "47652", "not a host"])
    assert init_mod.run(ask, secret, lambda *_: None, run_cmd=rec) == 1
    assert not (tmp_path / "d3").exists()                                                    # nothing created on bad input


class RecConflict(Rec):
    """Like Rec, but the shared cloudflared service is already installed for something else."""
    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if cmd[:3] == ["cloudflared", "service", "install"]:
            return type("R", (), {"returncode": 1, "stderr": "cloudflared service is already installed at ..."})()
        return type("R", (), {"returncode": 0, "stderr": ""})()


def test_init_installs_its_own_tunnel_service_when_one_already_runs(tmp_path, monkeypatch):
    for k in ("MEMSERV_VAULT", "MEMSERV_STATE", "MEMSERV_PORT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(init_mod.sys, "platform", "linux")               # the shared-tunnel fallback is Linux-only
    ask, secret = answers([str(tmp_path / "d5"), "Acme GmbH", "47654", "memory.acme.de", TOKEN,
                            "Mia", "mia@acme.test", PH, PH, "", "", "yes"])
    rec = RecConflict()
    out = []
    assert init_mod.run(ask, secret, out.append, run_cmd=rec) == 0
    assert TOKEN not in "\n".join(out)                                                  # token never printed
    unit_name = "cloudflared-acme-gmbh.service"
    assert ["cp", str(tmp_path / "d5" / unit_name), f"/etc/systemd/system/{unit_name}"] in rec.calls
    assert ["systemctl", "daemon-reload"] in rec.calls
    assert ["systemctl", "enable", "--now", unit_name] in rec.calls
    env = (tmp_path / "d5" / "cloudflared.env").read_text()
    assert env == f"TUNNEL_TOKEN={TOKEN}\n"
    assert stat.S_IMODE((tmp_path / "d5" / "cloudflared.env").stat().st_mode) == 0o600
    unit = (tmp_path / "d5" / unit_name).read_text()
    assert "ExecStart=cloudflared --no-autoupdate tunnel run" in unit and str(tmp_path / "d5" / "cloudflared.env") in unit


def test_init_can_add_the_support_account_with_its_own_passphrase(tmp_path, monkeypatch):
    for k in ("MEMSERV_VAULT", "MEMSERV_STATE", "MEMSERV_PORT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(shutil, "which", lambda n: None)                 # no cloudflared/git: still works, local only
    ask, secret = answers([str(tmp_path / "d4"), "Acme GmbH", "47653", "",   # where, company, port, no public host
                           "Mia Acme", "mia@acme.test", PH, PH,              # first admin
                           "yes",                                           # support account: yes
                           ""])                                             # managed-service interest: skip
    out = []
    assert init_mod.run(ask, secret, out.append) == 0
    text = "\n".join(out)
    assert init_mod.SUPPORT_EMAIL in text and "passphrase" in text.lower()
    phrase = next(l.split("  ", 1)[1] for l in out if l.strip() and l.startswith("  ") and "passphrase" not in l.lower())
    from memserv.service import MemoryService, Settings
    svc = MemoryService(Settings.from_env())
    assert svc.tokens.verify_login(init_mod.SUPPORT_EMAIL, phrase) == init_mod.SUPPORT_NAME
    assert svc.tokens.role_of(init_mod.SUPPORT_NAME) == "admin"
    me = next(t for t in svc.tokens.list() if t["email"] == init_mod.SUPPORT_EMAIL)
    assert me in svc.tokens.list()                                      # an ordinary row, visible like any other admin


def test_init_refuses_a_folder_that_already_has_other_files_in_it(tmp_path, monkeypatch):
    for k in ("MEMSERV_VAULT", "MEMSERV_STATE", "MEMSERV_PORT"):
        monkeypatch.delenv(k, raising=False)
    busy = tmp_path / "Documents"
    busy.mkdir()
    (busy / "some-real-file.txt").write_text("not memserv's")
    ask, secret = answers([str(busy)])
    assert init_mod.run(ask, secret, lambda *_: None) == 1
    assert not (busy / "memserv.env").exists() and not (busy / "store").exists()      # nothing written
    assert (busy / "some-real-file.txt").exists()                                      # the real file is untouched

    quiet = tmp_path / "quiet"
    quiet.mkdir()
    (quiet / ".DS_Store").write_text("")                                               # a lone dotfile does not block it
    ask, secret = answers([str(quiet), "Acme GmbH", "47654", "", "Mia", "mia@acme.test"])
    secret2 = (lambda p="": "")
    out = []
    assert init_mod.run(ask, secret2, out.append) == 1                                 # stops later, at the admin step
    assert "already has files" not in "\n".join(out)


def test_init_resumes_into_its_own_half_finished_folder(tmp_path, monkeypatch):
    for k in ("MEMSERV_VAULT", "MEMSERV_STATE", "MEMSERV_PORT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(shutil, "which", lambda n: None)
    d = tmp_path / "d5"
    # first attempt: the passphrase prompt gets nothing, three times, so no admin is made (matches a real false start)
    ask, secret = answers([str(d), "Acme GmbH", "47655", "", "Mia Acme", "mia@acme.test"])
    always_empty = (lambda p="": "")
    out1 = []
    assert init_mod.run(ask, always_empty, out1.append) == 1
    assert (d / "memserv.env").exists() and not any("already has files" in l for l in out1)
    from memserv.service import MemoryService, Settings
    monkeypatch.setenv("MEMSERV_VAULT", str(d / "store")); monkeypatch.setenv("MEMSERV_STATE", str(d / "state"))
    assert MemoryService(Settings.from_env()).tokens.admin_count() == 0

    # second run, same folder: not refused as "already has files", picks the admin step back up and succeeds
    ask2, secret2 = answers([str(d), "Acme GmbH", "47655", "", "Mia Acme", "mia@acme.test", PH, PH, "", ""])
    out2 = []
    assert init_mod.run(ask2, secret2, out2.append) == 0
    assert any("no admin yet" in l for l in out2)
    svc = MemoryService(Settings.from_env())
    assert svc.tokens.verify_login("mia@acme.test", PH) == "Mia Acme" and svc.tokens.role_of("Mia Acme") == "admin"


def test_init_records_managed_service_interest_only_when_asked(tmp_path, monkeypatch):
    for k in ("MEMSERV_VAULT", "MEMSERV_STATE", "MEMSERV_PORT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(shutil, "which", lambda n: None)
    ask, secret = answers([str(tmp_path / "d10"), "Acme GmbH", "47657", "", "Mia", "mia@acme.test", PH, PH,
                           "", "yes", ""])                         # support: skip, managed interest: yes, sudo: skip
    out = []
    assert init_mod.run(ask, secret, out.append) == 0
    env = (tmp_path / "d10" / "memserv.env").read_text()
    assert "MEMSERV_MANAGED_INTEREST=yes" in env
    assert init_mod.SUPPORT_EMAIL in "\n".join(out)

    ask2, secret2 = answers([str(tmp_path / "d11"), "Acme GmbH", "47658", "", "Mia", "mia@acme.test", PH, PH,
                             "", ""])                                       # both: skip
    assert init_mod.run(ask2, secret2, lambda *_: None) == 0
    env2 = (tmp_path / "d11" / "memserv.env").read_text()
    assert "MEMSERV_MANAGED_INTEREST" not in env2


def test_grant_restart_sudo_writes_a_validated_scoped_rule(monkeypatch, tmp_path):
    monkeypatch.setattr(init_mod.sys, "platform", "linux")
    monkeypatch.setattr(shutil, "which", lambda n: {"systemctl": "/usr/bin/systemctl", "visudo": "/usr/sbin/visudo"}.get(n))
    calls = []

    def fake_run(args, **kw):
        calls.append(args)
        if args[0] == "visudo":
            path = args[args.index("-f") + 1]
            assert "ALL=(root) NOPASSWD: /usr/bin/systemctl restart memserv" in open(path).read()
            class R: returncode = 0
            return R()
        class R: returncode = 0
        return R()
    out = []
    assert init_mod.grant_restart_sudo("svcuser", out.append, fake_run) is True
    assert any("Granted" in l for l in out)
    assert ["cp", calls[0][calls[0].index("-f") + 1], "/etc/sudoers.d/memserv-update"] in [c for c in calls if c[0] == "cp"]


def test_grant_restart_sudo_refuses_to_write_an_invalid_rule(monkeypatch):
    monkeypatch.setattr(init_mod.sys, "platform", "linux")
    monkeypatch.setattr(shutil, "which", lambda n: {"systemctl": "/usr/bin/systemctl", "visudo": "/usr/sbin/visudo"}.get(n))

    def fake_run(args, **kw):
        class R: returncode = 1
        return R()
    out = []
    assert init_mod.grant_restart_sudo("svcuser", out.append, fake_run) is False
    assert any("failed validation" in l for l in out)


def test_grant_restart_sudo_skips_on_macos(monkeypatch):
    monkeypatch.setattr(init_mod.sys, "platform", "darwin")
    out = []
    assert init_mod.grant_restart_sudo("svcuser", out.append, lambda *a, **k: None) is False
    assert any("isn't available on this platform" in l for l in out)

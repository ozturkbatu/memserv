from memserv.service import Settings


def _clear(monkeypatch):
    for k in ("MEMSERV_VAULT", "MEMSERV_STATE", "MEMSERV_PORT", "MEMSERV_BIND", "MEMSERV_HOME"):
        monkeypatch.delenv(k, raising=False)


def test_settings_loads_the_default_data_folders_env_file_with_no_shell_setup(tmp_path, monkeypatch):
    _clear(monkeypatch)
    home = tmp_path / "memserv-data"
    home.mkdir()
    (home / "memserv.env").write_text("MEMSERV_VAULT=/x/store\nMEMSERV_STATE=/x/state\nMEMSERV_PORT=47700\n")
    monkeypatch.setenv("MEMSERV_HOME", str(home))
    s = Settings.from_env()
    assert str(s.vault) == "/x/store" and str(s.state) == "/x/state" and s.port == 47700


def test_settings_prefers_an_explicit_environment_over_the_default_file(tmp_path, monkeypatch):
    _clear(monkeypatch)
    home = tmp_path / "memserv-data"
    home.mkdir()
    (home / "memserv.env").write_text("MEMSERV_VAULT=/from/file\nMEMSERV_STATE=/x/state\n")
    monkeypatch.setenv("MEMSERV_HOME", str(home))
    monkeypatch.setenv("MEMSERV_VAULT", "/from/shell")               # a second instance on the same machine
    s = Settings.from_env()
    assert str(s.vault) == "/from/shell"


def test_settings_still_errors_clearly_with_no_env_and_no_default_file(tmp_path, monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("MEMSERV_HOME", str(tmp_path / "nothing-here"))
    try:
        Settings.from_env()
        assert False, "expected SystemExit"
    except SystemExit as e:
        assert "MEMSERV_VAULT" in str(e)

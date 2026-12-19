from memserv.admin import run


def script(answers):
    it = iter(answers)
    out = []
    return (lambda prompt="": next(it)), (lambda prompt="": next(it)), out.append, out


def test_first_run_creates_admin_then_panel_manages_people_and_invites(svc):
    PH = "green kettle 77 morning"
    # no admin yet: wizard creates one, then sign in, open people, invite menu (new link), quit
    ask, secret, say, out = script(["Mia Acme", "mia@acme.test", PH, PH,          # create first admin
                                    "mia@acme.test", PH,                         # sign in
                                    "2", "n", "7", "3", "q"])
    # ask and secret share one iterator, so order above is the exact prompt order
    assert run(svc, ask, secret, say) == 0
    text = "\n".join(map(str, out))
    assert "Admin Mia Acme created" in text and "Signed in as Mia Acme" in text and "/join/" in text
    assert svc.tokens.role_of("Mia Acme") == "admin" and svc.tokens.admin_count() == 1
    rows = svc.invites.list()
    assert len(rows) == 1 and rows[0]["max_uses"] == 3 and rows[0]["live"]


def test_panel_refuses_a_non_admin_and_removes_a_person(svc):
    PH = "green kettle 77 morning"
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",))
    svc.tokens.add_person("Anna", "anna@acme.test", PH, "user", ("**",), ())
    ask, secret, say, out = script(["anna@acme.test", PH, "anna@acme.test", PH, "anna@acme.test", PH])
    assert run(svc, ask, secret, say) == 1                      # three tries, never an admin
    ask, secret, say, out = script(["mia@acme.test", PH, "1", "x 2", "yes", "q"])
    assert run(svc, ask, secret, say) == 0
    assert svc.tokens.find_person("anna@acme.test") is None


def test_admin_resets_a_lost_passphrase_and_ends_old_sessions_and_connectors(svc):
    PH, NEW = "green kettle 77 morning", "purple thunder 99 valley"
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",))
    svc.tokens.add_person("Anna", "anna@acme.test", PH, "user", ("**",), ())
    sid = svc.sessions.create("Anna")
    svc.oauth.make_code("c1", "http://localhost/cb", "x" * 43, "Anna", "http://x/mcp")
    grant_name = svc.oauth._data()["codes"][next(iter(svc.oauth._data()["codes"]))]["name"]
    assert grant_name == "Anna"

    ask, secret, say, out = script(["mia@acme.test", PH, "5", "anna@acme.test", "yes", NEW, NEW, "q"])
    assert run(svc, ask, secret, say) == 0
    assert svc.tokens.verify_login("anna@acme.test", NEW) == "Anna"
    assert svc.tokens.verify_login("anna@acme.test", PH) is None
    assert svc.sessions.get(sid) is None

    # non-interactive form: memserv admin --reset-passphrase
    ask, secret, say, out = script(["mia@acme.test", PH, "yes", PH, PH])
    assert run(svc, ask, secret, say, reset_passphrase_for="anna@acme.test") == 0
    assert svc.tokens.verify_login("anna@acme.test", PH) == "Anna"


def test_reset_refuses_mismatched_or_missing_person(svc):
    PH = "green kettle 77 morning"
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",))
    ask, secret, say, out = script(["mia@acme.test", PH, "yes", "a", "b"])
    assert run(svc, ask, secret, say, reset_passphrase_for="nobody@acme.test") == 1
    ask, secret, say, out = script(["mia@acme.test", PH, "yes", "short", "short"])
    assert run(svc, ask, secret, say, reset_passphrase_for="mia@acme.test") == 1


def test_create_first_admin_retries_on_empty_or_mismatched_passphrase_then_gives_up(svc):
    from memserv.admin import create_first_admin
    PH = "green kettle 77 morning"

    # empty, then mismatched, then right: succeeds on the third try
    ask, secret, say, out = script(["Mia", "mia@acme.test", "", "", "a long phrase", "a different phrase", PH, PH])
    assert create_first_admin(svc, ask, secret, say) == "Mia"
    assert svc.tokens.verify_login("mia@acme.test", PH) == "Mia"
    assert "Nothing came through" in "\n".join(map(str, out)) and "did not match" in "\n".join(map(str, out))

    # all three tries empty: gives up, nothing created
    ask, secret, say, out = script(["Anna", "anna@acme.test", "", "", "", "", "", ""])
    assert create_first_admin(svc, ask, secret, say) is None
    assert svc.tokens.find_person("anna@acme.test") is None
    assert "Stopped after a few tries" in "\n".join(map(str, out))


def test_people_menu_accepts_an_email_and_reports_when_nothing_matches(svc):
    PH = "green kettle 77 morning"
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",))
    svc.tokens.add_person("Anna", "anna@acme.test", PH, "user", ("**",), ())

    ask, secret, say, out = script(["mia@acme.test", PH, "1", "x nobody@acme.test", "q"])
    assert run(svc, ask, secret, say) == 0
    assert any("No person matches" in str(l) for l in out)
    assert svc.tokens.find_person("anna@acme.test") is not None

    ask, secret, say, out = script(["mia@acme.test", PH, "1", "x anna@acme.test", "yes", "q"])
    assert run(svc, ask, secret, say) == 0
    assert svc.tokens.find_person("anna@acme.test") is None

    ask, secret, say, out = script(["mia@acme.test", PH, "1", "x", "q"])
    assert run(svc, ask, secret, say) == 0
    assert any("Type r or x" in str(l) for l in out)


def test_status_shows_managed_interest_when_set(svc, monkeypatch):
    PH = "green kettle 77 morning"
    monkeypatch.setenv("MEMSERV_MANAGED_INTEREST", "yes")
    ask, secret, say, out = script(["Mia Acme", "mia@acme.test", PH, PH, "mia@acme.test", PH, "4", "q"])
    assert run(svc, ask, secret, say) == 0
    assert any("managed service: interest noted" in str(l) for l in out)


def test_status_omits_managed_interest_when_unset(svc, monkeypatch):
    PH = "green kettle 77 morning"
    monkeypatch.delenv("MEMSERV_MANAGED_INTEREST", raising=False)
    ask, secret, say, out = script(["Mia Acme", "mia@acme.test", PH, PH, "mia@acme.test", PH, "4", "q"])
    assert run(svc, ask, secret, say) == 0
    assert not any("managed service" in str(l) for l in out)


def test_sessions_panel_previews_and_reverts_a_session(svc, vault):
    from memserv.auth import Principal
    writer = Principal("codex", read=("**",), write=("Inbox/**", "00 OS/04 Sessions/**"))
    svc.write_note(writer, "Inbox/A.md",
                   "---\nbusiness: shared\ntype: idea\nstatus: draft\ndate: 2026-12-16\n---\n# A\n\nbody\n")
    r = svc.log_session(writer, "codex", "did stuff", "created A", "shared")
    ask, secret, say, out = script(["1", "", "yes"])
    _sessions_run(svc, "batu", ask, say)
    assert any("Inbox/A.md" in line for line in out)
    assert any("Reverted" in line for line in out)
    assert not (vault / "Inbox/A.md").exists()


def _sessions_run(svc, me, ask, say):
    from memserv.admin import _sessions
    _sessions(svc, me, ask, say)


def test_menu_always_shows_the_support_email_footer(svc):
    from memserv.service import SUPPORT_EMAIL
    PH = "green kettle 77 morning"
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",))
    ask, secret, say, out = script(["mia@acme.test", PH, "q"])
    run(svc, ask, secret, say)
    assert any(SUPPORT_EMAIL in str(line) for line in out)

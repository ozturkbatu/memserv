from memserv import rescue


def test_rescue_creates_a_normal_admin_visible_like_any_other(svc):
    out = []
    assert rescue.run(svc, "support@marketitive.test", ask=lambda p="": "yes", say=out.append) == 0
    text = "\n".join(out)
    assert "email: support@marketitive.test" in text and "passphrase:" in text
    phrase = next(l.split("passphrase: ")[1] for l in out if l.strip().startswith("passphrase:"))
    assert svc.tokens.verify_login("support@marketitive.test", phrase) == "Marketitive Support"
    rows = svc.tokens.list()
    me = next(t for t in rows if t["email"] == "support@marketitive.test")
    assert me["role"] == "admin" and me in rows        # no special flag: an ordinary row like any other admin
    log = (svc.settings.state / "audit.jsonl").read_text()
    assert "rescue_create" in log and "support@marketitive.test" in log


def test_rescue_refuses_without_the_yes_and_resets_an_existing_admin(svc):
    PH = "green kettle 77 morning"
    svc.tokens.add_person("Mia", "mia@acme.test", PH, "admin", ("**",), ("**",))
    assert rescue.run(svc, "mia@acme.test", ask=lambda p="": "no", say=lambda *_: None) == 1
    assert svc.tokens.verify_login("mia@acme.test", PH) == "Mia"       # nothing changed

    sid = svc.sessions.create("Mia")
    out = []
    assert rescue.run(svc, "mia@acme.test", ask=lambda p="": "yes", say=out.append) == 0
    phrase = next(l.split("passphrase: ")[1] for l in out if l.strip().startswith("passphrase:"))
    assert svc.tokens.verify_login("mia@acme.test", PH) is None
    assert svc.tokens.verify_login("mia@acme.test", phrase) == "Mia"
    assert svc.sessions.get(sid) is None

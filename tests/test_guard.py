import pytest

from memserv.auth import Principal
from memserv.write import WriteError, find_pii

FM = "---\nbusiness: shared\ntype: idea\nstatus: draft\ndate: 2026-12-16\n---\n# T\n\n{b}\n"
W = Principal("anna", read=("**",), write=("Inbox/**",))


@pytest.fixture
def guarded(svc):
    svc.index.policy.pii_guard = True
    return svc


def test_find_pii_refuses_real_identifiers_and_ignores_lookalikes():
    assert "IBAN" in find_pii("Konto DE89 3704 0044 0532 0130 00")[0]
    assert find_pii("Konto DE89 3704 0044 0532 0130 01")[0] == []               # checksum fails: not an IBAN
    assert "card number" in find_pii("Karte 4111 1111 1111 1111")[0]
    assert find_pii("Auftrag 1234 5678 9012 3456")[0] == []                     # fails the card checksum
    assert "tax or social-security number" in find_pii("Steuer-ID: 12 345 678 901")[0]
    assert find_pii("Rechnung 2026-0042 über 4.800 EUR")[0] == []
    refuse, warn = find_pii("Kontakt anna@acme.de oder +49 40 1234567")
    assert refuse == [] and len(warn) == 2


def test_guard_blocks_writes_only_when_switched_on(svc, guarded):
    with pytest.raises(WriteError) as e:
        svc.write_note(W, "Inbox/a.md", FM.format(b="IBAN DE89 3704 0044 0532 0130 00"))
    assert "IBAN" in str(e.value) and "DE89" not in str(e.value)                 # the value is never echoed back
    guarded.index.policy.pii_guard = False
    assert svc.write_note(W, "Inbox/a.md", FM.format(b="IBAN DE89 3704 0044 0532 0130 00"))["path"] == "Inbox/a.md"


def test_guard_warns_about_email_but_writes(guarded):
    r = guarded.write_note(W, "Inbox/b.md", FM.format(b="Ansprechpartner: info@acme.de"))
    assert r["warnings"] == ["contains an email address"]


def test_batch_writes_each_note_on_its_own(guarded):
    items = [{"path": "Inbox/ok.md", "content": FM.format(b="fine")},
             {"path": "Inbox/bad.md", "content": FM.format(b="Karte 4111 1111 1111 1111")},
             {"path": "Elsewhere/x.md", "content": FM.format(b="out of scope")}]
    r = guarded.write_notes(W, items)
    assert (r["written"], r["refused"]) == (1, 2)
    assert [x["ok"] for x in r["results"]] == [True, False, False]
    assert "4111" not in str(r)
    with pytest.raises(WriteError):
        guarded.write_notes(W, [{"path": f"Inbox/{i}.md", "content": FM.format(b="x")} for i in range(51)])


def test_bootstrap_gives_the_onboarding_playbook_to_admins_of_a_new_business(svc):
    svc.tokens.add_person("Mia", "mia@acme.test", "green kettle 77 morning", "admin", ("**",), ("**",))
    svc.tokens.add_person("Anna", "anna@acme.test", "green kettle 77 morning", "user", ("**",), ())
    mia, anna = svc.tokens.agent_principal("Mia"), svc.tokens.agent_principal("Anna")
    b = svc.bootstrap(mia)
    assert b["onboarding"] and "never ask for" in b["onboarding"].lower() and "write_notes" in b["tools"]
    assert svc.bootstrap(anna)["onboarding"] is None

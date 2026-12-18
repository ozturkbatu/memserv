import pytest

from memserv.auth import Principal
from memserv.write import WriteError

AGENT = Principal("codex", read=("**",), write=("Ontology/**", "Inbox/**"))
ONT = ("---\nbusiness: shared\ntype: ontology\nstatus: {status}\ndate: 2026-12-17\nversion: {v}\n{extra}---\n"
       "# Ontology - acme v{v}\n\n## Folders\n\n- Sales: deals\n\n## Open questions\n\n1. Is X a type?\n2. ~~Y?~~ decided\n")


def ont(v=1, status="proposed", extra=""):
    return ONT.format(v=v, status=status, extra=extra)


def test_agent_cannot_self_confirm(svc, vault):
    # the client asks for confirmed + a confirmer: the server ignores both
    svc.write_note(AGENT, "Ontology/Ontology - acme v1.md", ont(1, "confirmed", "confirmed_by: agent\nconfirmed_at: 2026-12-17\n"))
    text = (vault / "Ontology/Ontology - acme v1.md").read_text()
    assert "status: \"proposed\"" in text or "status: proposed" in text
    assert "confirmed_by" not in text and "confirmed_at" not in text
    assert [o["status"] for o in svc.writer.ontologies()] == ["proposed"]


def test_ontology_needs_version(svc):
    with pytest.raises(WriteError):
        svc.write_note(AGENT, "Ontology/x.md", "---\nbusiness: shared\ntype: ontology\nstatus: proposed\ndate: 2026-12-17\n---\n# x\n")


def test_confirm_loads_into_bootstrap_and_freezes(svc, vault):
    svc.write_note(AGENT, "Ontology/Ontology - acme v1.md", ont(1))
    assert svc.bootstrap(AGENT)["ontologies"] == []
    assert [p["path"] for p in svc.bootstrap(AGENT)["ontology_proposals"]] == ["Ontology/Ontology - acme v1.md"]
    r = svc.writer.confirm_ontology("Ontology/Ontology - acme v1.md", "Batuhan")
    assert r["confirmed_by"] == "Batuhan" and r["open_questions_left"] == 1
    b = svc.bootstrap(AGENT)
    assert len(b["ontologies"]) == 1 and "Sales: deals" in b["ontologies"][0]["content"]
    assert b["ontology_proposals"] == []
    # confirmed notes are frozen for agents, replace and append alike
    sha = svc.read(AGENT, "Ontology/Ontology - acme v1.md")["sha"]
    for mode in ("replace", "append"):
        with pytest.raises(WriteError) as e:
            svc.write_note(AGENT, "Ontology/Ontology - acme v1.md", ont(1) if mode == "replace" else "\nmore\n",
                           mode=mode, expected_sha=sha)
        assert e.value.code == 409


def test_confirm_requires_name_and_proposed_status(svc):
    svc.write_note(AGENT, "Ontology/Ontology - acme v1.md", ont(1))
    with pytest.raises(WriteError):
        svc.writer.confirm_ontology("Ontology/Ontology - acme v1.md", "  ")
    with pytest.raises(WriteError) as e:
        svc.writer.confirm_ontology("Inbox/nothing.md", "B")
    assert e.value.code == 404
    svc.writer.confirm_ontology("Ontology/Ontology - acme v1.md", "B")
    with pytest.raises(WriteError) as e:
        svc.writer.confirm_ontology("Ontology/Ontology - acme v1.md", "B")
    assert e.value.code == 409


def test_new_version_supersedes_old(svc, vault):
    svc.write_note(AGENT, "Ontology/Ontology - acme v1.md", ont(1))
    svc.writer.confirm_ontology("Ontology/Ontology - acme v1.md", "B")
    svc.write_note(AGENT, "Ontology/Ontology - acme v2.md", ont(2))
    svc.write_note(AGENT, "Ontology/Ontology - acme v3.md", ont(3))
    r = svc.writer.confirm_ontology("Ontology/Ontology - acme v3.md", "B")
    assert r["superseded"] == ["Ontology/Ontology - acme v1.md"]
    assert "superseded" in (vault / "Ontology/Ontology - acme v1.md").read_text()
    # an older proposal can never be confirmed after a newer one
    with pytest.raises(WriteError) as e:
        svc.writer.confirm_ontology("Ontology/Ontology - acme v2.md", "B")
    assert e.value.code == 409
    assert [o["version"] for o in svc.bootstrap(AGENT)["ontologies"]] == [3]


def test_bootstrap_respects_scope(svc):
    svc.write_note(AGENT, "Ontology/Ontology - acme v1.md", ont(1))
    svc.writer.confirm_ontology("Ontology/Ontology - acme v1.md", "B")
    narrow = Principal("narrow", read=("Inbox/**",), write=())
    assert svc.bootstrap(narrow)["ontologies"] == []


def test_extra_businesses_from_policy(svc):
    note = "---\nbusiness: acme\ntype: idea\nstatus: draft\ndate: 2026-12-17\n---\n# T\n\nbody\n"
    with pytest.raises(WriteError):
        svc.write_note(AGENT, "Inbox/a.md", note)
    svc.index.policy.extra_businesses = ("acme",)
    svc.write_note(AGENT, "Inbox/a.md", note)


def test_session_log_accepts_the_instances_own_business(svc):
    admin = Principal("admin", read=("**",), write=("**",), max_visibility="private", admin=True)
    with pytest.raises(WriteError):
        svc.log_session(admin, "codex", "Setup", "did things", "acme")
    svc.index.policy.extra_businesses = ("acme",)
    assert svc.log_session(admin, "codex", "Setup", "did things", "acme")["path"].endswith(".md")

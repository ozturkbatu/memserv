import shutil
from pathlib import Path

import httpx
import pytest

from memserv.auth import Principal
from memserv.push import PushError, local_notes, plan, push
from memserv.write import WriteError
from test_server import H, live  # noqa: F401  (live-server fixture)

ING = Principal("ingester", read=("**",), write=("Acme/**",), ingest=True)


def derived(title="T", body="body", label="acme", extra=""):
    return f"---\ntitle: {title}\nvisibility: internal\nderived: true\nsource_label: {label}\n{extra}---\n# {title}\n\n{body}\n"


def test_batch_writes_then_reports_unchanged(svc, vault):
    r = svc.writer.ingest_batch(ING, [{"path": "Acme/a.md", "content": derived("A")}], [])
    assert (r["written"], r["unchanged"], r["refused"]) == (1, 0, [])
    assert (vault / "Acme/a.md").exists() and not svc.search(ING, "body")["abstained"]
    r = svc.writer.ingest_batch(ING, [{"path": "Acme/a.md", "content": derived("A")}], [])
    assert (r["written"], r["unchanged"]) == (0, 1)
    r = svc.writer.ingest_batch(ING, [{"path": "Acme/a.md", "content": derived("A", "changed text")}], [])
    assert r["written"] == 1


def test_needs_the_ingest_permission(svc):
    plain = Principal("p", write=("Acme/**",))
    with pytest.raises(WriteError) as e:
        svc.writer.ingest_batch(plain, [{"path": "Acme/a.md", "content": derived()}], [])
    assert e.value.code == 403
    with pytest.raises(WriteError):
        svc.writer.ingest_state(plain)


def test_refuses_what_it_must(svc, vault):
    human = "---\nbusiness: shared\ntype: idea\nstatus: draft\ndate: 2026-12-18\n---\n# Human\n\nwritten by a person\n"
    (vault / "Acme").mkdir()
    (vault / "Acme/human.md").write_text(human)
    items = [
        {"path": "Acme/human.md", "content": derived("overwrite attempt")},              # a person's note exists
        {"path": "Acme/notderived.md", "content": human},                                  # not derived
        {"path": "Acme/secret.md", "content": derived("S", "key sk-" + "A" * 30)},         # secret
        {"path": "Other/x.md", "content": derived()},                                      # outside scope
        {"path": "Acme/.hidden.md", "content": derived()},                                 # hidden
        {"path": "Acme/onto.md", "content": derived("O", extra="type: ontology\n")},       # ontology via ingest
        {"path": "Acme/ok.md", "content": derived("Fine")},
    ]
    r = svc.writer.ingest_batch(ING, items, [])
    assert r["written"] == 1 and len(r["refused"]) == 6
    assert (vault / "Acme/human.md").read_text() == human
    assert not (vault / "Acme/secret.md").exists()


def test_delete_only_derived_in_scope(svc, vault):
    svc.writer.ingest_batch(ING, [{"path": "Acme/a.md", "content": derived("A")}], [])
    (vault / "Acme/human.md").write_text("---\nbusiness: shared\ntype: idea\nstatus: draft\ndate: 2026-12-18\n---\n# H\n")
    svc.index.sync(force=True)
    r = svc.writer.ingest_batch(ING, [], ["Acme/a.md", "Acme/human.md", "98 Administrative/01 Projects/Watchdog Agent.md", "Acme/missing.md"])
    assert r["deleted"] == 1 and len(r["refused"]) == 3
    assert not (vault / "Acme/a.md").exists() and (vault / "Acme/human.md").exists()
    assert svc.search(ING, "body")["abstained"]


def test_state_lists_only_derived(svc, vault):
    svc.writer.ingest_batch(ING, [{"path": "Acme/a.md", "content": derived("A")}], [])
    s = svc.writer.ingest_state(ING, "Acme")["notes"]
    assert list(s) == ["Acme/a.md"] and s["Acme/a.md"]["source_label"] == "acme"
    assert svc.writer.ingest_state(ING, "01 Marketitive")["notes"] == {}


def test_plan_guards():
    t1, t2 = derived("A"), derived("B")
    from memserv.notes import sha_of
    remote = {"p/a.md": {"sha": sha_of(t1), "source_label": "acme"}, "p/b.md": {"sha": "old", "source_label": "acme"},
              "p/gone.md": {"sha": "x", "source_label": "acme"}, "p/other.md": {"sha": "x", "source_label": "someone-else"}}
    p = plan({"p/a.md": t1, "p/b.md": t2}, remote)
    assert p["upserts"] == ["p/b.md"] and p["deletes"] == ["p/gone.md"] and p["unchanged"] == 1   # other source untouched
    with pytest.raises(PushError):
        plan({}, remote)                                   # empty source: never delete everything
    many = {f"p/{i}.md": {"sha": "x", "source_label": "acme"} for i in range(30)}
    with pytest.raises(PushError):
        plan({"p/keep.md": t1}, many)                      # mass delete needs a flag
    assert len(plan({"p/keep.md": t1}, many, allow_mass_delete=True)["deletes"]) == 30


def test_confirm_key_belongs_to_a_person_and_is_not_listed(svc):
    svc.tokens.create("owner", read=["**"])
    key = svc.tokens.set_confirm_key("owner")
    assert key.startswith("cfk_") and svc.tokens.confirmer(None, key) == "owner"
    assert svc.tokens.confirmer(None, "cfk_wrong") is None and svc.tokens.confirmer(None, None) is None
    assert svc.tokens.set_confirm_key("nobody") is None
    listed = svc.tokens.list()[0]
    assert "confirm_hash" not in listed and listed["has_confirm_key"] is True
    assert svc.tokens.verify(key) is None                  # a confirm key is never a login token


DRIVE = Path.home() / "Documents/memserv-test-data/fake-client-drive"


@pytest.mark.skipif(not DRIVE.exists(), reason="fake client drive not available")
def test_end_to_end_ingest_locally_push_to_server(live, tmp_path):  # noqa: F811
    from memserv.ingest import ingest
    base, tokens, svc = live
    tokens["ing"] = svc.tokens.create("ing", read=["**"], write=["Nordlicht/**"], ingest=True)
    src = tmp_path / "drive"
    shutil.copytree(DRIVE, src)
    staging = tmp_path / "staging"
    staging.mkdir()
    ingest(src, staging, prefix="Nordlicht", source_label="nordlicht")
    n_local = len(local_notes(staging, "Nordlicht"))
    assert n_local > 10
    rep = push(staging, "Nordlicht", base, tokens["ing"])
    assert rep["written"] == n_local and rep["refused"] == []
    found = httpx.get(f"{base}/v1/search", params={"q": "Showroom Eppendorf Montage"}, headers=H(tokens["ing"])).json()
    assert not found["abstained"]
    # nothing held back by the gate ever reaches the server
    for q in ("Gehaltsabrechnung Netto", "Lebenslauf Katja"):
        assert httpx.get(f"{base}/v1/search", params={"q": q}, headers=H(tokens["ing"])).json()["abstained"]
    again = push(staging, "Nordlicht", base, tokens["ing"])
    assert (again["written"], again["deleted"], again["unchanged"]) == (0, 0, n_local)
    # the source file disappears: the note goes too
    (src / "01_Vertrieb" / "Vertriebsprozess.docx").unlink()
    ingest(src, staging, prefix="Nordlicht", source_label="nordlicht")
    gone = push(staging, "Nordlicht", base, tokens["ing"])
    assert gone["deleted"] == 1
    # a token without the ingest permission cannot use the endpoints
    assert httpx.get(f"{base}/v1/ingest/state", headers=H(tokens["hermes"])).status_code == 403

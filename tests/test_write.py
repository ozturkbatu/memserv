import json
import subprocess

import pytest

from memserv.auth import LOCAL_ADMIN, Principal
from memserv.notes import split_frontmatter
from memserv.write import WriteError, find_secrets, normalize_path

FM = "---\nbusiness: shared\ntype: idea\nstatus: draft\ndate: 2026-12-16\n---\n# {t}\n\n{b}\n"
WRITER = Principal("codex", read=("**",), write=("00 OS/08 Agent Output/**", "00 OS/04 Sessions/**", "Inbox/**"))


def note(t="T", b="body"):
    return FM.format(t=t, b=b)


def test_create_then_searchable_and_committed(svc, vault):
    r = svc.write_note(WRITER, "Inbox/Idea One.md", note("Idea One", "flamingo strategy"))
    assert r["committed"] is True
    assert (vault / "Inbox/Idea One.md").exists()
    assert not svc.search(WRITER, "flamingo strategy")["abstained"]
    log = subprocess.run(["git", "-C", str(vault), "log", "--format=%an|%s", "-1"], capture_output=True, text=True).stdout
    assert log.startswith("codex|memserv: create")


def test_scope_enforced(svc):
    with pytest.raises(WriteError) as e:
        svc.write_note(WRITER, "01 Marketitive/Evil.md", note())
    assert e.value.code == 403


def test_protected_paths_need_admin(svc):
    wide = Principal("w", write=("**",))
    for p in ("CLAUDE.md", "AGENTS.md", "00 OS/02 Agent/Instructions/x.md"):
        with pytest.raises(WriteError) as e:
            svc.write_note(wide, p, note(), mode="create")
        assert e.value.code == 403
    svc.write_note(Principal("a", write=("**",), admin=True), "00 OS/02 Agent/Instructions/x.md", note())


@pytest.mark.parametrize("bad", ["../x.md", "/etc/x.md", "a/../b.md", ".hidden/x.md", "a/.x.md", "x.txt", "", "a//b.md", "x\x00.md"])
def test_path_traversal_rejected(bad):
    with pytest.raises(WriteError):
        normalize_path(bad)


def test_symlink_escape_blocked(svc, vault, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (vault / "Inbox").mkdir(exist_ok=True)
    (vault / "Inbox" / "link").symlink_to(outside)
    with pytest.raises(WriteError):
        svc.write_note(WRITER, "Inbox/link/pwn.md", note())
    assert not (outside / "pwn.md").exists()


def test_secrets_refused_without_echo(svc):
    key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2"
    with pytest.raises(WriteError) as e:
        svc.write_note(WRITER, "Inbox/Leak.md", note("Leak", f"my key {key}"))
    assert key not in str(e.value)
    assert find_secrets("-----BEGIN RSA PRIVATE KEY-----")
    assert find_secrets("AKIAABCDEFGHIJKLMNOP")
    assert not find_secrets("task-design risk-assessment sk-short")


def test_frontmatter_required_on_create(svc):
    with pytest.raises(WriteError):
        svc.write_note(WRITER, "Inbox/NoFm.md", "# just text\n")
    with pytest.raises(WriteError):
        svc.write_note(WRITER, "Inbox/BadType.md", note().replace("type: idea", "type: banana"))
    with pytest.raises(WriteError):
        svc.write_note(WRITER, "Inbox/BadBiz.md", note().replace("business: shared", "business: acme"))
    with pytest.raises(WriteError):  # client type requires stage, industry, contact
        svc.write_note(WRITER, "Inbox/C.md", note().replace("type: idea", "type: client"))


def test_create_never_overwrites(svc):
    svc.write_note(WRITER, "Inbox/Once.md", note())
    with pytest.raises(WriteError) as e:
        svc.write_note(WRITER, "Inbox/Once.md", note())
    assert e.value.code == 409


def test_replace_needs_current_sha(svc):
    svc.write_note(WRITER, "Inbox/R.md", note("R", "v1"))
    sha = svc.read(WRITER, "Inbox/R.md")["sha"]
    with pytest.raises(WriteError) as e:
        svc.write_note(WRITER, "Inbox/R.md", note("R", "v2"), mode="replace")
    assert e.value.code == 428
    with pytest.raises(WriteError) as e:
        svc.write_note(WRITER, "Inbox/R.md", note("R", "v2"), mode="replace", expected_sha="0" * 64)
    assert e.value.code == 409
    svc.write_note(WRITER, "Inbox/R.md", note("R", "v2"), mode="replace", expected_sha=sha)
    assert "v2" in svc.read(WRITER, "Inbox/R.md")["content"]


def test_append(svc):
    svc.write_note(WRITER, "Inbox/A.md", note("A", "first"))
    svc.write_note(WRITER, "Inbox/A.md", "second line", mode="append")
    c = svc.read(WRITER, "Inbox/A.md")["content"]
    assert "first" in c and c.rstrip().endswith("second line")


def test_log_session(svc):
    r = svc.log_session(WRITER, "codex", "Fix: the thing/../x", "Did stuff.", "shared")
    assert r["path"].startswith("00 OS/04 Sessions/") and ".." not in r["path"]
    assert "source: codex" in svc.read(WRITER, r["path"])["content"]
    with pytest.raises(WriteError):
        svc.log_session(WRITER, "codex", "x", "y", "nope")


def test_audit_never_contains_content(svc, tmp_path):
    svc.write_note(WRITER, "Inbox/Aud.md", note("Aud", "needle-in-content"))
    with pytest.raises(WriteError):
        svc.write_note(WRITER, "Inbox/Aud2.md", note("Aud2", "sk-" + "Zz9Yy8Xx7Ww6Vv5Uu4Tt3Ss2"))
    text = (tmp_path / "state" / "audit.jsonl").read_text()
    assert "needle-in-content" not in text and "Zz9Yy8" not in text
    assert all(json.loads(line)["client"] == "codex" for line in text.splitlines() if "write_note" in line)


def test_snapshot_commits_outside_edits_then_noops(svc, vault):
    (vault / "Outside Edit.md").write_text("edited by LiveSync\n")
    assert svc.writer.snapshot()["committed"] is True
    assert svc.writer.snapshot() == {"committed": False, "reason": "no changes"}
    out = subprocess.run(["git", "-C", str(vault), "log", "--format=%s", "-1"], capture_output=True, text=True).stdout
    assert out.strip() == "memserv: snapshot"


def test_author_is_stamped_from_the_token_and_survives_replace(tmp_path):
    from memserv.auth import Principal
    from memserv.index import Index
    from memserv.policy import Policy
    from memserv.write import Writer
    vault = tmp_path / "v"
    vault.mkdir()
    idx = Index(vault, tmp_path / "i.sqlite3", Policy(git_commit=False))
    w = Writer(idx, tmp_path / "audit.jsonl")
    anna = Principal("anna-claude", write=("**",))
    ben = Principal("ben-codex", write=("**",))
    note = '---\nauthor: "forged"\nbusiness: shared\ntype: resource\nstatus: active\ndate: 2026-12-17\n---\n\n# T\n\nbody\n'
    r = w.write_note(anna, "T.md", note)
    text = (vault / "T.md").read_text()
    assert 'author: "anna-claude"' in text and "forged" not in text
    r2 = w.write_note(ben, "T.md", note.replace("body", "new"), mode="replace", expected_sha=r["sha"])
    text = (vault / "T.md").read_text()
    assert 'author: "anna-claude"' in text and 'edited_by: "ben-codex"' in text
    w.write_note(ben, "T.md", "more", mode="append")
    assert 'edited_by: "ben-codex"' in (vault / "T.md").read_text()


RETIRED = "---\nbusiness: shared\ntype: idea\nstatus: retired\ndate: 2026-12-16\n---\n# {t}\n\nbody\n"


def test_remove_note_requires_admin(svc):
    svc.write_note(WRITER, "Inbox/Gone.md", RETIRED.format(t="Gone"))
    with pytest.raises(WriteError) as e:
        svc.remove_note(WRITER, "Inbox/Gone.md", "codex")
    assert e.value.code == 403


def test_remove_note_requires_already_retired(svc):
    svc.write_note(WRITER, "Inbox/Active.md", note("Active"))
    with pytest.raises(WriteError) as e:
        svc.remove_note(LOCAL_ADMIN, "Inbox/Active.md", "admin")
    assert e.value.code == 409


def test_remove_note_deletes_and_commits(svc, vault):
    svc.write_note(WRITER, "Inbox/Gone2.md", RETIRED.format(t="Gone2"))
    res = svc.remove_note(LOCAL_ADMIN, "Inbox/Gone2.md", "admin")
    assert res == {"path": "Inbox/Gone2.md", "deleted": True, "committed": True}
    assert not (vault / "Inbox/Gone2.md").exists()
    assert svc.index.get("Inbox/Gone2.md") is None
    log = subprocess.run(["git", "-C", str(vault), "log", "--format=%an|%s", "-1"], capture_output=True, text=True).stdout
    assert log.startswith("admin|memserv: hard-delete")


def test_retired_notes_lists_only_retired(svc):
    svc.write_note(WRITER, "Inbox/Keep.md", note("Keep"))
    svc.write_note(WRITER, "Inbox/Ret.md", RETIRED.format(t="Ret"))
    paths = {r["path"] for r in svc.retired_notes(LOCAL_ADMIN)}
    assert "Inbox/Ret.md" in paths and "Inbox/Keep.md" not in paths


def test_session_commits_groups_same_author_writes_before_the_log_note(svc):
    svc.write_note(WRITER, "Inbox/A.md", note("A"))
    svc.write_note(WRITER, "Inbox/B.md", note("B"))
    r = svc.log_session(WRITER, "codex", "did stuff", "created A and B", "shared")
    info = svc.session_commits(LOCAL_ADMIN, r["path"])
    assert info["log_commit"]["path"] == r["path"] and info["log_commit"]["author"] == "codex"
    assert {c["path"] for c in info["content"]} == {"Inbox/A.md", "Inbox/B.md"}
    assert [c["path"] for c in info["content"]] == ["Inbox/A.md", "Inbox/B.md"]  # oldest first


def test_session_commits_stops_at_a_different_author(svc):
    other = Principal("hermes", write=("Inbox/**",))
    svc.write_note(other, "Inbox/Other.md", note("Other"))
    svc.write_note(WRITER, "Inbox/Mine.md", note("Mine"))
    r = svc.log_session(WRITER, "codex", "did stuff", "created Mine", "shared")
    info = svc.session_commits(LOCAL_ADMIN, r["path"])
    assert {c["path"] for c in info["content"]} == {"Inbox/Mine.md"}


def test_session_commits_stops_at_a_time_gap(svc, monkeypatch):
    import time
    from memserv.write import Writer
    svc.write_note(WRITER, "Inbox/Old.md", note("Old"))
    monkeypatch.setattr(Writer, "SESSION_GAP_SECONDS", 0)
    time.sleep(1.2)                                           # any real gap now exceeds the (shrunk) threshold
    svc.write_note(WRITER, "Inbox/New.md", note("New"))
    r = svc.log_session(WRITER, "codex", "did stuff", "created New", "shared")
    info = svc.session_commits(LOCAL_ADMIN, r["path"])
    assert {c["path"] for c in info["content"]} == {"Inbox/New.md"}


def test_revert_session_removes_notes_and_retires_the_log_note(svc, vault):
    svc.write_note(WRITER, "Inbox/A.md", note("A"))
    svc.write_note(WRITER, "Inbox/B.md", note("B"))
    r = svc.log_session(WRITER, "codex", "did stuff", "created A and B", "shared")
    res = svc.revert_session(LOCAL_ADMIN, r["path"], "batu")
    assert set(res["reverted"]) == {"Inbox/A.md", "Inbox/B.md"} and res["retired_log"] is True
    assert not (vault / "Inbox/A.md").exists() and not (vault / "Inbox/B.md").exists()
    assert svc.index.get("Inbox/A.md") is None
    assert "status: \"retired\"" in (vault / r["path"]).read_text()
    assert svc.index.get(r["path"])["status"] == "retired"


def test_revert_session_can_skip_a_note(svc, vault):
    svc.write_note(WRITER, "Inbox/A.md", note("A"))
    svc.write_note(WRITER, "Inbox/B.md", note("B"))
    r = svc.log_session(WRITER, "codex", "did stuff", "created A and B", "shared")
    res = svc.revert_session(LOCAL_ADMIN, r["path"], "batu", skip_paths={"Inbox/B.md"})
    assert res["reverted"] == ["Inbox/A.md"] and res["skipped"] == ["Inbox/B.md"]
    assert not (vault / "Inbox/A.md").exists() and (vault / "Inbox/B.md").exists()


def test_revert_session_aborts_cleanly_on_conflict(svc, vault):
    r0 = svc.write_note(WRITER, "Inbox/A.md", note("A", "first"))
    r = svc.log_session(WRITER, "codex", "did stuff", "created A", "shared")
    svc.write_note(WRITER, "Inbox/A.md", note("A", "completely different content now"),
                   mode="replace", expected_sha=r0["sha"])
    res = svc.revert_session(LOCAL_ADMIN, r["path"], "batu")
    assert res["reverted"] == [] and "changed again after this session" in res["reason"]
    assert "completely different content now" in (vault / "Inbox/A.md").read_text()
    assert split_frontmatter((vault / r["path"]).read_text())[0]["status"] != "retired"


def test_revert_session_requires_admin(svc):
    r = svc.log_session(WRITER, "codex", "did stuff", "nothing much", "shared")
    with pytest.raises(WriteError) as e:
        svc.revert_session(WRITER, r["path"], "codex")
    assert e.value.code == 403


def test_exclusive_token_rejects_an_overlapping_write(svc):
    writer = Principal("hermes", write=("Inbox/**",), exclusive=True)
    from memserv.write import _inflight
    _inflight.add("hermes")   # simulate a write already in progress on another thread
    try:
        with pytest.raises(WriteError) as e:
            svc.write_note(writer, "Inbox/A.md", note("A"))
        assert e.value.code == 409 and "already in progress" in str(e.value)
    finally:
        _inflight.discard("hermes")
    svc.write_note(writer, "Inbox/A.md", note("A"))  # works once the slot is free


def test_non_exclusive_token_is_unaffected_by_an_inflight_name_collision(svc):
    from memserv.write import _inflight
    writer = Principal("hermes", write=("Inbox/**",), exclusive=False)
    _inflight.add("hermes")
    try:
        svc.write_note(writer, "Inbox/A.md", note("A"))  # not exclusive: ignores the inflight set entirely
    finally:
        _inflight.discard("hermes")


def test_exclusive_token_batch_write_does_not_self_block(svc):
    writer = Principal("hermes", write=("Inbox/**",), exclusive=True)
    res = svc.write_notes(writer, [{"path": "Inbox/A.md", "content": note("A")},
                                   {"path": "Inbox/B.md", "content": note("B")}])
    assert all(r["ok"] for r in res["results"])

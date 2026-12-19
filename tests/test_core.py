from memserv.auth import LOCAL_ADMIN, Principal
from memserv.notes import extract_links, parse_note, split_frontmatter
from memserv.policy import match_glob


def test_hidden_dirs_not_indexed(svc):
    assert svc.index.get(".obsidian/hidden.md") is None
    assert svc.index.stats()["notes"] == 10


def test_frontmatter_and_links():
    p = parse_note("a/b.md", "---\nproject: \"[[X/Y]]\"\ntype: project\n---\n# T\n\ntext [[Z|alias]] and `[[code]]`\n")
    assert p.title == "T" and p.type == "project"
    kinds = {(r, k) for r, k in p.links}
    assert ("X/Y", "project") in kinds and ("Z", "wikilink") in kinds
    assert not any(r == "code" for r, _ in p.links)


def test_bad_frontmatter_does_not_crash():
    fm, body, ok = split_frontmatter("---\nfoo: [unclosed\n---\nbody\n")
    assert ok is False and fm == {}


def test_search_finds_with_citation(svc):
    r = svc.search(LOCAL_ADMIN, "Watchdog sandbox")
    assert not r["abstained"]
    assert r["results"][0]["path"] == "98 Administrative/01 Projects/Watchdog Agent.md"  # session log downranked


def test_search_abstains_on_nonsense(svc):
    assert svc.search(LOCAL_ADMIN, "quantum zebra toaster")["abstained"] is True
    assert svc.search(LOCAL_ADMIN, "the of and")["abstained"] is True


def test_retired_notes_excluded_by_default(svc):
    paths = [x["path"] for x in svc.search(LOCAL_ADMIN, "old plan GitHub sync")["results"]]
    assert "98 Administrative/01 Projects/Old Plan.md" not in paths
    paths = [x["path"] for x in svc.search(LOCAL_ADMIN, "old plan GitHub sync", include_retired=True)["results"]]
    assert "98 Administrative/01 Projects/Old Plan.md" in paths


def test_list_notes_retired_and_status_filters(svc):
    paths = {n["path"] for n in svc.list_notes(LOCAL_ADMIN, prefix="98 Administrative/01 Projects/")}
    assert "98 Administrative/01 Projects/Old Plan.md" not in paths
    paths = {n["path"] for n in svc.list_notes(LOCAL_ADMIN, prefix="98 Administrative/01 Projects/",
                                               include_retired=True)}
    assert "98 Administrative/01 Projects/Old Plan.md" in paths
    superseded = svc.list_notes(LOCAL_ADMIN, status="superseded", include_retired=True)
    assert {n["path"] for n in superseded} == {"98 Administrative/01 Projects/Old Plan.md"}
    assert svc.list_notes(LOCAL_ADMIN, business="nonexistent-business") == []


def test_private_hidden_from_internal_token(svc):
    internal = Principal("c", max_visibility="internal")
    assert svc.search(internal, "anniversary surprise")["abstained"] is True
    assert not svc.search(LOCAL_ADMIN, "anniversary surprise")["abstained"]


def test_read_scope_enforced(svc):
    scoped = Principal("c", read=("98 Administrative/**",))
    assert svc.search(scoped, "Fixit")["abstained"] is True
    assert not svc.search(scoped, "Watchdog")["abstained"]


def test_turkish_folding(svc):
    for q in ("istanbul toplanti", "İstanbul toplantı", "sirket kurulusu"):
        assert not svc.search(LOCAL_ADMIN, q)["abstained"], q


def test_german_prefix(svc):
    assert not svc.search(LOCAL_ADMIN, "Entscheidung Fahrplan")["abstained"]


def test_query_injection_is_safe(svc):
    for q in ('"', "a AND OR NOT (", "NEAR(", "title:foo*", "'; DROP TABLE notes;--"):
        svc.search(LOCAL_ADMIN, q)  # must not raise
    assert svc.index.stats()["notes"] == 10


def test_graph_edges_resolve(svc):
    g = svc.graph(LOCAL_ADMIN)
    kinds = {e["kind"] for e in g["edges"]}
    assert {"wikilink", "project", "superseded_by"} <= kinds
    assert all(n["id"] for n in g["nodes"])


def test_backlinks_and_path(svc):
    bl = svc.backlinks(LOCAL_ADMIN, "98 Administrative/01 Projects/Memory Service.md")
    assert {b["path"] for b in bl} == {"98 Administrative/01 Projects/Watchdog Agent.md"}
    bl_all = svc.backlinks(LOCAL_ADMIN, "98 Administrative/01 Projects/Memory Service.md", include_retired=True)
    assert {b["path"] for b in bl_all} == {"98 Administrative/01 Projects/Watchdog Agent.md",
                                           "98 Administrative/01 Projects/Old Plan.md"}
    p = svc.graph_path(LOCAL_ADMIN, "00 OS/MOC - Vault Index.md", "98 Administrative/01 Projects/Memory Service.md")
    assert p["hops"] == 2


def test_neighbors_excludes_retired_by_default(svc):
    near = svc.neighbors(LOCAL_ADMIN, "98 Administrative/01 Projects/Memory Service.md", depth=1)
    paths = {n["path"] for n in near["nodes"]}
    assert "98 Administrative/01 Projects/Old Plan.md" not in paths
    near_all = svc.neighbors(LOCAL_ADMIN, "98 Administrative/01 Projects/Memory Service.md", depth=1,
                             include_retired=True)
    assert "98 Administrative/01 Projects/Old Plan.md" in {n["path"] for n in near_all["nodes"]}


def test_graph_respects_visibility(svc):
    internal = Principal("c", max_visibility="internal")
    assert all(n["visibility"] != "private" for n in svc.graph(internal)["nodes"])


def test_graph_exposes_hub_flag(svc, vault):
    (vault / "Hub.md").write_text(
        "---\nbusiness: shared\ntype: moc\nstatus: active\ndate: 2026-12-16\nhub: true\n---\n# Hub\n")
    svc.index.sync()
    nodes = {n["path"]: n for n in svc.graph(LOCAL_ADMIN)["nodes"]}
    assert nodes["Hub.md"]["hub"] is True
    assert all(nodes[p]["hub"] is False for p in nodes if p != "Hub.md")


def test_incremental_sync(svc, vault):
    (vault / "New.md").write_text("---\nbusiness: shared\ntype: idea\nstatus: draft\ndate: 2026-12-16\n---\n# New\n\nzeppelin\n")
    r = svc.index.sync()
    assert r.added == 1
    assert not svc.search(LOCAL_ADMIN, "zeppelin")["abstained"]
    (vault / "New.md").unlink()
    assert svc.index.sync().removed == 1
    assert svc.search(LOCAL_ADMIN, "zeppelin")["abstained"]


def test_glob():
    assert match_glob("a/b/c.md", "**") and match_glob("a/b/c.md", "a/**")
    assert match_glob("CLAUDE.md", "CLAUDE.md") and not match_glob("x/CLAUDE.md", "CLAUDE.md")
    assert not match_glob("a/b/c.md", "a/*")

import io
import json
import zipfile

from memserv.cli import main
from memserv.ingest import ingest

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def mk_docx(path, paras):
    body = "".join(
        f'<w:p><w:pPr><w:pStyle w:val="{st}"/></w:pPr><w:r><w:t>{t}</w:t></w:r></w:p>' for st, t in paras)
    styles = '<w:styles %s><w:style w:styleId="H1"><w:name w:val="heading 1"/></w:style>' \
             '<w:style w:styleId="P"><w:name w:val="Normal"/></w:style></w:styles>' % W
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("docProps/core.xml", '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                   'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>Anna Beispiel</dc:creator>'
                   '<cp:lastModifiedBy>Ben Muster</cp:lastModifiedBy></cp:coreProperties>')
        z.writestr("word/document.xml", f"<w:document {W}><w:body>{body}</w:body></w:document>")
        z.writestr("word/styles.xml", styles)


def mk_pptx(path, slides):
    with zipfile.ZipFile(path, "w") as z:
        for i, texts in enumerate(slides, 1):
            ps = "".join(f"<a:p><a:r><a:t>{t}</a:t></a:r></a:p>" for t in texts)
            z.writestr(f"ppt/slides/slide{i}.xml", f"<p:sld {A} xmlns:p='p'><p:cSld>{ps}</p:cSld></p:sld>")


def mk_xlsx(path, rows):
    sheet = "".join(
        f'<row r="{i}">' + "".join(
            f'<c r="{chr(65 + j)}{i}" t="inlineStr"><is><t>{v}</t></is></c>' for j, v in enumerate(r)) + "</row>"
        for i, r in enumerate(rows, 1))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {S} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                   '<sheets><sheet name="Leads" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet {S}><sheetData>{sheet}</sheetData></worksheet>")


def make_source(tmp_path):
    src = tmp_path / "drive"
    (src / "Acme" / "Strategy").mkdir(parents=True)
    mk_docx(src / "Acme" / "Strategy" / "Pricing Plan.docx",
            [("H1", "Pricing"), ("P", "We compare against Competitor Study and list tiers.")])
    mk_docx(src / "Acme" / "Competitor Study.docx", [("H1", "Competitors"), ("P", "See also missing-notes.md for details.")])
    mk_pptx(src / "Acme" / "Pitch Deck.pptx", [["Welcome", "Why now"], ["Pricing Plan", "Three tiers"]])
    mk_xlsx(src / "Acme" / "Leads.xlsx", [["name", "city"]] + [[f"n{i}", "Hamburg"] for i in range(150)])
    (src / "Acme" / "notes.md").write_text("# Notes\n\nplain markdown\n")
    (src / "Acme" / "photo.png").write_bytes(b"\x89PNG")
    (src / "Acme" / "~$lock.docx").write_bytes(b"x")
    return src


def test_converts_office_files_with_full_text(tmp_path):
    src, dest = make_source(tmp_path), tmp_path / "store"
    rep = ingest(src, dest, prefix="Projects", group_depth=1)
    plan = (dest / "Projects/Acme/Strategy/Pricing Plan.docx.md").read_text()
    assert "business: acme" in plan and "derived: true" in plan and "conversion: full" in plan
    assert "## Pricing" in plan and "list tiers" in plan
    assert "author: Anna Beispiel" in plan and "last_modified_by: Ben Muster" in plan
    deck = (dest / "Projects/Acme/Pitch Deck.pptx.md").read_text()
    assert "Slide 2: Pricing Plan" in deck and "Three tiers" in deck
    leads = (dest / "Projects/Acme/Leads.xlsx.md").read_text()
    assert "150 data rows; first 100 shown" in leads and "conversion: table-summary" in leads
    assert "| n99 | Hamburg |" in leads and "n120" not in leads
    assert (dest / "Projects/Acme/notes.md").exists()
    assert {s["source"] for s in rep.skipped} == {"Acme/photo.png"}  # lock file ignored, png unsupported


def test_infers_links_and_flags_dangling_refs(tmp_path):
    src, dest = make_source(tmp_path), tmp_path / "store"
    rep = ingest(src, dest, group_depth=1)
    plan = (dest / "Acme/Strategy/Pricing Plan.docx.md").read_text()
    assert "[[Competitor Study.docx]]" in plan and "inferred" in plan
    assert {"in": "Acme/Competitor Study.docx", "reference": "missing-notes.md"} in rep.unresolved


def test_idempotent_and_removes_deleted_sources(tmp_path):
    src, dest = make_source(tmp_path), tmp_path / "store"
    ingest(src, dest)
    again = ingest(src, dest)
    assert again.written == [] and len(again.unchanged) == 5
    (src / "Acme" / "Pitch Deck.pptx").unlink()
    third = ingest(src, dest)
    assert third.removed == ["Acme/Pitch Deck.pptx.md"]
    assert not (dest / "Acme/Pitch Deck.pptx.md").exists()


def test_changed_source_is_rewritten(tmp_path):
    src, dest = make_source(tmp_path), tmp_path / "store"
    ingest(src, dest)
    (src / "Acme" / "notes.md").write_text("# Notes\n\nedited\n")
    rep = ingest(src, dest)
    assert rep.written == ["Acme/notes.md"]


def test_scanned_or_damaged_files_are_reported_not_fatal(tmp_path):
    src, dest = tmp_path / "s", tmp_path / "d"
    src.mkdir()
    (src / "broken.docx").write_bytes(b"not a zip")
    (src / "scan.pdf").write_bytes(b"%PDF-1.4\n")
    rep = ingest(src, dest)
    assert len(rep.failed) == 2 and rep.written == []


def test_ingested_notes_are_searchable(tmp_path, monkeypatch, capsys):
    src, vault = make_source(tmp_path), tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("MEMSERV_VAULT", str(vault))
    monkeypatch.setenv("MEMSERV_STATE", str(tmp_path / "state"))
    assert main(["ingest", str(src), "--dest", str(vault), "--prefix", "Projects", "--group-depth", "1"]) == 0
    capsys.readouterr()
    main(["index"])
    capsys.readouterr()
    main(["search", "three tiers"])
    out = json.loads(capsys.readouterr().out)
    hits = out["results"] if isinstance(out, dict) else out
    assert any("Pitch Deck" in h["path"] for h in hits)
    assert all(h["business"] == "acme" for h in hits)


def test_folder_grouping_policy_fills_missing_business(tmp_path, monkeypatch, capsys):
    vault, state = tmp_path / "v", tmp_path / "st"
    (vault / "Clients" / "Zeta Corp").mkdir(parents=True)
    (vault / "Clients" / "Zeta Corp" / "a.md").write_text("# Alpha plan\n\nbody\n")
    (vault / "Clients" / "Zeta Corp" / "b.md").write_text("---\nbusiness: other\n---\n# Beta\n\nbody\n")
    state.mkdir()
    (state / "policy.toml").write_text('[[groups]]\nprefix = "Clients"\ndepth = 1\n')
    monkeypatch.setenv("MEMSERV_VAULT", str(vault))
    monkeypatch.setenv("MEMSERV_STATE", str(state))
    main(["index"])
    capsys.readouterr()
    main(["search", "plan"])
    out = json.loads(capsys.readouterr().out)
    hits = out["results"] if isinstance(out, dict) else out
    assert hits[0]["business"] == "zeta-corp"


def test_ingest_requires_dest(tmp_path, capsys):
    import pytest
    with pytest.raises(SystemExit):
        main(["ingest", str(tmp_path)])


def test_sheets_with_personal_data_columns_are_schema_only(tmp_path):
    src, dest = tmp_path / "s", tmp_path / "d"
    src.mkdir()
    mk_xlsx(src / "people.xlsx", [["fullName", "email"], ["Erika Testfrau", "erika@example.test"]])
    (src / "contacts.csv").write_text("company,Telefon\nMuster GmbH,040-000000\n")
    ingest(src, dest)
    x = (dest / "people.xlsx.md").read_text()
    assert "1 data rows. Values not mirrored" in x and "fullName, email" in x
    assert "Erika" not in x and "example.test" not in x
    c = (dest / "contacts.csv.md").read_text()
    assert "Muster" not in c and "040-000000" not in c


def test_file_references_resolve_across_separators_and_extensions(tmp_path):
    src, dest = tmp_path / "s", tmp_path / "d"
    src.mkdir()
    mk_docx(src / "audience.docx", [("P", "See plan-automation-ideas.md and gone-file.md.")])
    mk_docx(src / "plan-automation ideas.docx", [("P", "Ideas.")])
    rep = ingest(src, dest)
    assert "[[plan-automation ideas.docx]]" in (dest / "audience.docx.md").read_text()
    assert [u["reference"] for u in rep.unresolved] == ["gone-file.md"]


def test_tooling_folders_are_not_ingested(tmp_path):
    src, dest = tmp_path / "s", tmp_path / "d"
    for d in ["node_modules/x", "pkg/__pycache__", "myenv/lib", "lib/foo.dist-info", "real"]:
        (src / d).mkdir(parents=True)
        (src / d / "readme.txt").write_text("text")
    (src / "myenv" / "pyvenv.cfg").write_text("home = /usr")
    rep = ingest(src, dest)
    assert rep.written == ["real/readme.txt.md"]
    assert sorted(rep.skipped_folders) == ["lib/foo.dist-info", "myenv", "node_modules", "pkg/__pycache__"]


def test_files_with_secrets_are_skipped(tmp_path):
    src, dest = tmp_path / "s", tmp_path / "d"
    src.mkdir()
    fake = "AKIA" + "A" * 16
    (src / "evidence.md").write_text(f"found key {fake} in the config")
    rep = ingest(src, dest)
    assert rep.written == [] and "AWS access key" in rep.skipped[0]["reason"]
    assert fake not in json.dumps(rep.as_dict())
    assert not (dest / "evidence.md").exists()


def test_second_source_does_not_delete_the_first(tmp_path):
    a, b, dest = tmp_path / "a", tmp_path / "b", tmp_path / "d"
    a.mkdir(), b.mkdir()
    (a / "one.md").write_text("one")
    (b / "two.md").write_text("two")
    ingest(a, dest, prefix="A")
    rep = ingest(b, dest, prefix="B")
    assert rep.removed == [] and (dest / "A/one.md").exists()


def test_empty_source_refuses_to_delete(tmp_path):
    import pytest
    src, dest = tmp_path / "s", tmp_path / "d"
    src.mkdir()
    (src / "one.md").write_text("one")
    ingest(src, dest)
    (src / "one.md").unlink()
    with pytest.raises(SystemExit, match="refusing to delete"):
        ingest(src, dest)
    assert (dest / "one.md").exists()


def test_common_word_titles_are_not_link_targets(tmp_path):
    src, dest = tmp_path / "s", tmp_path / "d"
    src.mkdir()
    (src / "IMPACT.md").write_text("findings of the audit")
    (src / "architecture.md").write_text("boxes")
    (src / "essay.md").write_text("The impact of architecture on teams is large.")
    ingest(src, dest)
    assert "[[" not in (dest / "essay.md").read_text()


def test_long_documents_are_split_and_parts_cleaned_up(tmp_path):
    src, dest = tmp_path / "s", tmp_path / "d"
    src.mkdir()
    (src / "Big Book.txt").write_text("\n\n".join(f"Paragraph {i} " + "word " * 100 for i in range(400)))
    ingest(src, dest)
    parent = (dest / "Big Book.txt.md").read_text()
    parts = sorted((dest / "Big Book.txt parts").glob("*.md"))
    assert len(parts) >= 4 and "split into" in parent
    assert all(p.stat().st_size < 60_000 for p in parts)
    joined = "".join(p.read_text() for p in parts)
    assert all(f"Paragraph {i} " in joined for i in range(400))
    assert ingest(src, dest).written == []
    (src / "Big Book.txt").write_text("now short")
    rep = ingest(src, dest)
    assert len(rep.removed) == len(parts) and not list((dest / "Big Book.txt parts").glob("*.md"))


# ---- incremental runs, safe deletes, books, review queue, html

import os as _os

import pytest

from memserv import ingest as ing


def _src(tmp_path, **files):
    src = tmp_path / "s"
    for name, text in files.items():
        f = src / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    return src, tmp_path / "d"


def test_unchanged_files_are_not_converted_again(tmp_path):
    src, dest = _src(tmp_path, **{"a.txt": "alpha", "b.txt": "bravo"})
    assert ingest(src, dest).converted == 2
    assert ingest(src, dest).converted == 0
    (src / "c.txt").write_text("charlie")
    assert ingest(src, dest).converted == 1
    _os.utime(src / "a.txt", ns=(1, 1))  # new date, same content
    assert ingest(src, dest).converted == 0


def test_moved_file_is_not_converted_again(tmp_path):
    src, dest = _src(tmp_path, **{"a.txt": "alpha", "b.txt": "bravo"})
    ingest(src, dest)
    (src / "sub").mkdir()
    (src / "a.txt").rename(src / "sub" / "a.txt")
    rep = ingest(src, dest)
    assert rep.converted == 0 and rep.written == ["sub/a.txt.md"] and rep.removed == ["a.txt.md"]


def test_another_source_cannot_take_over_a_prefix(tmp_path):
    a, b, dest = tmp_path / "a", tmp_path / "b", tmp_path / "d"
    a.mkdir(), b.mkdir()
    (a / "one.md").write_text("one")
    (b / "two.md").write_text("two")
    ingest(a, dest, prefix="P")
    with pytest.raises(SystemExit, match="belongs to another source"):
        ingest(b, dest, prefix="P")
    assert (dest / "P/one.md").exists() and not (dest / "P/two.md").exists()


def test_same_source_at_a_new_path_with_source_id(tmp_path):
    src, dest = _src(tmp_path, **{"a.txt": "alpha"})
    ingest(src, dest, source_id="client-drive")
    moved = src.rename(tmp_path / "elsewhere")
    assert ingest(moved, dest, source_id="client-drive").removed == []


def test_failed_read_keeps_the_existing_note(tmp_path):
    src, dest = tmp_path / "s", tmp_path / "d"
    src.mkdir()
    mk_docx(src / "plan.docx", [("P", "the good version")])
    ingest(src, dest)
    (src / "plan.docx").write_bytes(b"half synced")
    rep = ingest(src, dest)
    assert rep.failed and rep.removed == []
    assert "the good version" in (dest / "plan.docx.md").read_text()
    rep = ingest(src, dest)  # still failing on the next run, still kept
    assert rep.removed == [] and (dest / "plan.docx.md").exists()
    (src / "plan.docx").unlink()
    (src / "other.txt").write_text("x")
    assert ingest(src, dest).removed == ["plan.docx.md"]


def test_isbn_detection():
    assert ing.find_isbn("Copyright 2023. ISBN 978-0-306-40615-7 (hardcover)") == "9780306406157"
    assert ing.find_isbn("ISBN-10: 0-306-40615-2") == "0306406152"
    assert ing.find_isbn("ISBN 978-0-306-40615-8") is None  # bad checksum
    assert ing.find_isbn("call us on 978 0306 406157") is None  # no ISBN label


def test_pdf_with_isbn_becomes_a_card_and_takes_a_summary(tmp_path, monkeypatch):
    src, dest = _src(tmp_path, **{"Some Book.pdf": "stand-in"})
    monkeypatch.setattr(ing, "pdf_info", lambda data: {"pages": 320, "isbn": "9780306406157", "toc": ["- Chapter One"]})
    monkeypatch.setitem(ing.CONVERTERS, ".pdf", lambda d, p: pytest.fail("a book must not be fully extracted"))
    ingest(src, dest)
    card = (dest / "Some Book.pdf.md").read_text()
    assert "type: book" in card and "9780306406157" in card and "Chapter One" in card
    assert ing.review_queue(dest, "")["books_without_summary"] == [{"source": "Some Book.pdf", "isbn": "9780306406157", "opening": None}]
    with pytest.raises(SystemExit, match="summary-source"):
        ing.decide(dest, "", "Some Book.pdf", summary="unsourced")
    ing.decide(dest, "", "Some Book.pdf", summary="It is about tests.", summary_source="https://example.test/b", by="agent")
    ingest(src, dest)
    card = (dest / "Some Book.pdf.md").read_text()
    assert "## Summary" in card and "It is about tests." in card and "summary_source: https://example.test/b" in card
    assert ing.review_queue(dest, "")["books_without_summary"] == []


def test_long_pdf_without_isbn_waits_for_a_decision(tmp_path, monkeypatch):
    src, dest = _src(tmp_path, **{"Handbook.pdf": "stand-in"})
    monkeypatch.setattr(ing, "pdf_info", lambda data: {"pages": 140, "isbn": None, "toc": []})
    monkeypatch.setitem(ing.CONVERTERS, ".pdf", lambda d, p: ing.Converted("how we onboard people\n", "full"))
    rep = ingest(src, dest)
    assert "140 pages" in rep.held[0]["reasons"][0] and not (dest / "Handbook.pdf.md").exists()
    ing.decide(dest, "", "Handbook.pdf", action="full", by="agent")
    ingest(src, dest)
    assert "how we onboard people" in (dest / "Handbook.pdf.md").read_text()


@pytest.mark.parametrize("name,text", [
    ("Lohnabrechnung_Mai.txt", "Brutto 1000"),
    ("doc.txt", "Lebenslauf\nErika Testfrau"),
    ("doc.txt", "Vertragspartner\nGeburtsdatum: 01.02.1990"),
    ("doc.txt", "Bitte zahlen auf DE89 3704 0044 0532 0130 00 bis Freitag"),
    ("doc.txt", " ".join(f"p{i}@example.test" for i in range(25))),
])
def test_possible_personal_data_is_held(tmp_path, name, text):
    src, dest = _src(tmp_path, **{name: text})
    rep = ingest(src, dest)
    assert len(rep.held) == 1 and rep.written == []


def test_personal_data_decision_and_change(tmp_path):
    src, dest = _src(tmp_path, **{"doc.txt": "Lebenslauf\nErika Testfrau"})
    ingest(src, dest)
    ing.decide(dest, "", "doc.txt", action="full", by="Batu")
    ingest(src, dest)
    assert "reviewed_by: Batu" in (dest / "doc.txt.md").read_text()
    (src / "doc.txt").write_text("Lebenslauf\nErika Testfrau, new version with more in it")
    rep = ingest(src, dest)  # changed content is asked about again, and the approved note goes
    assert len(rep.held) == 1 and rep.removed == ["doc.txt.md"]


def test_skip_decision_removes_the_note(tmp_path):
    src, dest = _src(tmp_path, **{"a.txt": "alpha", "b.txt": "bravo"})
    ingest(src, dest)
    ing.decide(dest, "", "a.txt", action="skip")
    assert ingest(src, dest).removed == ["a.txt.md"]


def test_no_decision_overrides_the_secret_check(tmp_path):
    src, dest = _src(tmp_path, **{"a.txt": "key " + "AKIA" + "B" * 16})
    ingest(src, dest)
    ing.decide(dest, "", "a.txt", action="full")
    assert ingest(src, dest).written == []


def test_html_is_converted_without_scripts(tmp_path):
    html = """<html><head><style>.x{color:red}</style><script>var hidden = 1</script></head><body>
    <h1>Quarterly review</h1><p>Revenue grew in the north region.</p><ul><li>Hire two people</li></ul>
    <table><tr><th>Region</th><th>Deals</th></tr><tr><td>North</td><td>12</td></tr></table></body></html>"""
    src, dest = _src(tmp_path, **{"review.html": html})
    ingest(src, dest)
    t = (dest / "review.html.md").read_text()
    assert "## Quarterly review" in t and "- Hire two people" in t and "| North | 12 |" in t
    assert "hidden" not in t and "color:red" not in t


def test_javascript_only_html_takes_an_agent_note(tmp_path):
    src, dest = _src(tmp_path, **{"app.html": "<div id=root></div><script>render()</script>"})
    rep = ingest(src, dest)
    assert rep.held == [{"source": "app.html", "reasons": ["HTML page that only renders with JavaScript"]}]
    ing.decide(dest, "", "app.html", action="note", summary="ROI calculator for sales calls.", summary_source="app.html", by="agent")
    ingest(src, dest)
    assert "ROI calculator for sales calls." in (dest / "app.html.md").read_text()


def test_search_returns_one_result_per_split_document(tmp_path, monkeypatch, capsys):
    body = "\n\n".join(f"Paragraph {i} about onboarding procedure " + "word " * 100 for i in range(400))
    src, vault = _src(tmp_path, **{"Operations Handbook.txt": body, "short.txt": "onboarding procedure in short"})
    vault.mkdir()
    ingest(src, vault)
    monkeypatch.setenv("MEMSERV_VAULT", str(vault))
    monkeypatch.setenv("MEMSERV_STATE", str(tmp_path / "state"))
    main(["index"])
    capsys.readouterr()
    main(["search", "onboarding procedure"])
    hits = json.loads(capsys.readouterr().out)["results"]
    docs = [h.get("document", h["path"]) for h in hits]
    assert len(docs) == len(set(docs))
    assert set(docs) == {"Operations Handbook.txt.md", "short.txt.md"}


def test_agent_can_supply_an_isbn_with_the_card_decision(tmp_path, monkeypatch):
    src, dest = _src(tmp_path, **{"Big.pdf": "stand-in"})
    monkeypatch.setattr(ing, "pdf_info", lambda data: {"pages": 300, "isbn": None, "toc": []})
    monkeypatch.setitem(ing.CONVERTERS, ".pdf", lambda d, p: ing.Converted("text\n", "full"))
    assert ingest(src, dest).held
    with pytest.raises(SystemExit, match="not a valid ISBN"):
        ing.decide(dest, "", "Big.pdf", action="card", isbn="9780306406158")
    ing.decide(dest, "", "Big.pdf", action="card", isbn="978-0-306-40615-7", by="agent")
    ingest(src, dest)
    assert "isbn: '9780306406157'" in (dest / "Big.pdf.md").read_text() or "isbn: \"9780306406157\"" in (dest / "Big.pdf.md").read_text() or "9780306406157" in (dest / "Big.pdf.md").read_text()


def test_card_shows_opening_text_and_a_decision_can_be_cleared(tmp_path, monkeypatch):
    src, dest = _src(tmp_path, **{"Real Book.pdf": "stand-in"})
    opening = "Chapter 1. The anatomy of attention begins with a simple observation about screens."
    monkeypatch.setattr(ing, "pdf_info", lambda data: {"pages": 300, "isbn": "9780306406157", "toc": [], "opening": opening})
    monkeypatch.setitem(ing.CONVERTERS, ".pdf", lambda d, p: pytest.fail("no full extraction"))
    ingest(src, dest)
    assert opening in (dest / "Real Book.pdf.md").read_text()
    assert ing.review_queue(dest, "")["books_without_summary"][0]["opening"] == opening
    ing.decide(dest, "", "Real Book.pdf", summary="Wrong book.", summary_source="x")
    ingest(src, dest)
    assert "Wrong book." in (dest / "Real Book.pdf.md").read_text()
    ing.decide(dest, "", "Real Book.pdf", clear=True)
    ingest(src, dest)
    assert "Wrong book." not in (dest / "Real Book.pdf.md").read_text()


def test_values_matching_a_personal_word_do_not_make_a_sheet_personal():
    from memserv.ingest import _is_personal
    # "Instagram" as a value in a channel column is not a handle column
    assert not _is_personal([["Datum", "Kanal", "Thema"], ["2026-12-01", "Instagram", "Showroom"]])
    # a header with a real personal column still counts, also below a one-cell title row
    assert _is_personal([["Kundenliste"], ["Firma", "E-Mail", "Telefon"], ["A", "a@b.example", "040"]])
    assert _is_personal([["Name", "Instagram"], ["x", "@x"]])


def test_cli_refuses_empty_paths(tmp_path, capsys):
    from memserv.cli import main
    (tmp_path / "s").mkdir()
    assert main(["ingest", "", "--dest", str(tmp_path / "d")]) == 2
    assert main(["ingest", str(tmp_path / "s"), "--dest", ""]) == 2
    assert main(["review", "list", "--dest", "", "--prefix", "x"]) == 2
    assert not (tmp_path / "d").exists()


def test_tool_default_authors_are_not_people():
    from memserv.ingest import _person
    for tool in ("openpyxl", "python-docx", "Steve Canny", "Microsoft Office User", "Admin", "Anonymous", "Adobe Acrobat 23"):
        assert not _person(tool)
    assert _person("Anna Beispiel")


def test_exclude_leaves_folders_out_and_is_remembered(tmp_path):
    from memserv.ingest import ingest
    src, dest = tmp_path / "drive", tmp_path / "store"
    (src / "Vertrieb").mkdir(parents=True)
    (src / "Privat" / "Familie").mkdir(parents=True)
    (src / "HR").mkdir()
    (src / "Vertrieb" / "Angebot.md").write_text("# Angebot\n\nEin Angebot fuer einen Kunden.\n")
    (src / "Privat" / "Familie" / "Urlaub.md").write_text("# Urlaub\n\nPrivat.\n")
    (src / "HR" / "Gehalt.md").write_text("# Gehalt\n\nPersonal.\n")
    rep = ingest(src, dest, prefix="Acme", exclude=("privat", "HR/*"))
    assert sorted(rep.excluded) == ["HR/Gehalt.md", "Privat"]
    assert [p.name for p in (dest / "Acme").rglob("*.md")] == ["Angebot.md"]
    # a later run without the option still leaves them out
    rep = ingest(src, dest, prefix="Acme")
    assert len(rep.excluded) == 2
    assert not list((dest / "Acme").rglob("Urlaub*"))
    # excluding a folder that was already ingested removes its notes
    (src / "Marketing").mkdir()
    (src / "Marketing" / "Plan.md").write_text("# Plan\n\nKampagne.\n")
    ingest(src, dest, prefix="Acme", exclude=("Vertrieb", "Privat", "HR"))
    assert not list((dest / "Acme").rglob("Angebot*")) and list((dest / "Acme").rglob("Plan*"))
    # excluding everything is refused, never silently deleting the whole mirror
    with pytest.raises(SystemExit):
        ingest(src, dest, prefix="Acme", exclude=("Vertrieb", "Privat", "HR", "Marketing"))

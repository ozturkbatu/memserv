import json

from memserv.cli import main
from memserv.infer import infer


def test_infer_reports_structure_names_and_duplicates(tmp_path):
    s = tmp_path / "store"
    for i in range(6):
        d = s / "Clients" / "Acme"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"Meeting {i}.md").write_text(
            f"---\ntitle: Meeting {i}\nstatus: done\n---\n# Meeting {i}\n\n## Decisions\n\nAnna Berger from Acme GmbH agreed "
            f"with the team about the Atlas rollout. See [[Meeting {max(i - 1, 0)}]].\n")
    (s / "Clients" / "Acme" / "Offer (1).md").write_text("# Offer\n\nbody\n")
    (s / "Clients" / "Acme" / "Offer.md").write_text("# Offer\n\nbody\n")
    (s / ".ingest").mkdir()
    (s / ".ingest" / "x.md").write_text("ignore me")
    r = infer(s)
    assert r["documents"] == 8
    assert any(f["path"] == "Clients/Acme" and f["documents"] == 8 for f in r["folders"])
    assert r["frontmatter_keys"]["status"]["common"] == {"done": 6}
    names = {n["name"]: n for n in r["recurring_names"]}
    assert "Anna Berger" in names and "person-like" in names["Anna Berger"]["hint"]
    assert "Acme GmbH" in names and "legal suffix" in names["Acme GmbH"]["hint"]
    assert {"heading": "decisions", "documents": 6} in r["recurring_headings"]
    assert r["link_clusters"][0]["size"] >= 5
    assert any("Clients/Acme/Offer.md" in d for d in r["duplicates_or_versions"])


def test_infer_cli(tmp_path, capsys):
    (tmp_path / "a.md").write_text("# A\n")
    assert main(["infer", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["documents"] == 1

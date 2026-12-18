import tarfile

import pytest

from memserv.backup import make_backup, verify


def test_backup_contains_store_and_state_but_not_the_index_and_prunes(svc, vault, tmp_path):
    svc.tokens.create("a")
    svc.index.sync_if_stale()
    dest = tmp_path / "bk"
    first = make_backup(svc.settings, dest, keep=2, now=1_000_000)
    with tarfile.open(first) as tar:
        names = tar.getnames()
    assert any(n.startswith("store/") and n.endswith(".md") for n in names)
    assert "state/tokens.json" in names and not any("index.sqlite3" in n for n in names)
    assert verify(first) > 0 and (first.stat().st_mode & 0o777) == 0o600
    make_backup(svc.settings, dest, keep=2, now=1_000_100)
    make_backup(svc.settings, dest, keep=2, now=1_000_200)
    assert len(list(dest.glob("memserv-*.tar.gz"))) == 2 and not first.exists()


def test_backup_refuses_a_folder_inside_the_store(svc, vault):
    with pytest.raises(SystemExit):
        make_backup(svc.settings, vault / "backups")

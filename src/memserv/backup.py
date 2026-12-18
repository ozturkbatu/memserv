"""`memserv backup`: one dated archive of the store (with its git history) and the settings, safe to copy offsite.

The search index is left out because it rebuilds itself. The archive holds hashed passphrases and token hashes, so
keep it somewhere only you can read (an encrypted disk, a restic or rclone-crypt repository)."""
from __future__ import annotations

import os
import tarfile
import time
from pathlib import Path

from .service import Settings

KEEP_DEFAULT = 14


def make_backup(settings: Settings, dest: Path, keep: int = KEEP_DEFAULT, now: float | None = None) -> Path:
    dest = dest.expanduser().resolve()
    for p in (settings.vault.resolve(), settings.state.resolve()):
        if dest == p or p in dest.parents:
            raise SystemExit(f"the backup folder must be outside {p}")
    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o700)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    out = dest / f"memserv-{stamp}.tar.gz"
    tmp = dest / f".{out.name}.part"

    def skip_index(ti: tarfile.TarInfo):
        return None if ti.name.split("/")[-1].startswith("index.sqlite3") else ti

    with tarfile.open(tmp, "w:gz") as tar:
        tar.add(settings.vault, arcname="store")
        tar.add(settings.state, arcname="state", filter=skip_index)
    os.chmod(tmp, 0o600)
    os.replace(tmp, out)
    old = sorted(dest.glob("memserv-*.tar.gz"))
    for f in old[:-keep] if keep > 0 else []:
        f.unlink()
    return out


def verify(archive: Path) -> int:
    """Open the archive and count its Markdown notes; raises if it is damaged."""
    with tarfile.open(archive, "r:gz") as tar:
        return sum(1 for m in tar.getmembers() if m.name.startswith("store/") and m.name.endswith(".md") and "/.git/" not in m.name)

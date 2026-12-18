"""memserv push: upload the notes that `memserv ingest` produced on the client's machine.

The files were converted, gated and reviewed locally: anything held back or refused never reaches this step.
Only changed notes are uploaded; notes whose source disappeared are deleted on the server (derived notes only).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

from .notes import sha_of, split_frontmatter


class PushError(Exception):
    pass


def local_notes(staging: Path, prefix: str) -> dict[str, str]:
    """Derived notes below staging/prefix, keyed by their path relative to staging."""
    base = staging / prefix if prefix else staging
    out: dict[str, str] = {}
    for f in sorted(base.rglob("*.md")):
        rel = f.relative_to(staging)
        if any(part.startswith(".") for part in rel.parts):
            continue
        text = f.read_text(encoding="utf-8")
        fm = split_frontmatter(text)[0]
        if str(fm.get("derived")).lower() == "true":
            out[rel.as_posix()] = text
    return out


def plan(local: dict[str, str], remote: dict[str, dict], allow_mass_delete: bool = False) -> dict:
    """What to upload and delete. Raises PushError for the cases that look like a mistake."""
    labels = {split_frontmatter(t)[0].get("source_label") for t in local.values()}
    upserts = [p for p, t in local.items() if p not in remote or remote[p]["sha"] != sha_of(t)]
    stale = [p for p, r in remote.items() if p not in local and r.get("source_label") in labels]
    if remote and not local:
        raise PushError("nothing to upload but the server holds notes: wrong folder or an unmounted source. Refusing to delete everything.")
    if len(stale) > max(10, len(remote) // 2) and not allow_mass_delete:
        raise PushError(f"{len(stale)} of {len(remote)} notes would be deleted. If that is right, run again with --allow-mass-delete.")
    return {"upserts": upserts, "deletes": stale, "unchanged": len(local) - len(upserts)}


def _call(method: str, url: str, token: str, body: dict | None = None) -> dict:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get("error", "")
        except Exception:  # noqa: BLE001
            detail = ""
        raise PushError(f"server answered {e.code}: {detail}") from None
    except urllib.error.URLError as e:
        raise PushError(f"cannot reach the server: {e.reason}") from None


def push(staging: Path, prefix: str, server: str, token: str, dry_run: bool = False,
         allow_mass_delete: bool = False, batch: int = 100) -> dict:
    server = server.rstrip("/")
    local = local_notes(staging, prefix)
    from urllib.parse import quote
    remote = _call("GET", f"{server}/v1/ingest/state?prefix={quote(prefix)}", token)["notes"]
    p = plan(local, remote, allow_mass_delete)
    report = {"to_upload": len(p["upserts"]), "to_delete": len(p["deletes"]), "unchanged": p["unchanged"],
              "dry_run": dry_run, "written": 0, "deleted": 0, "refused": []}
    if dry_run:
        return report
    items = [("u", x) for x in p["upserts"]] + [("d", x) for x in p["deletes"]]
    for i in range(0, len(items), batch):
        chunk = items[i:i + batch]
        res = _call("POST", f"{server}/v1/ingest/batch", token, {
            "upserts": [{"path": x, "content": local[x]} for k, x in chunk if k == "u"],
            "deletes": [x for k, x in chunk if k == "d"]})
        report["written"] += res["written"]
        report["deleted"] += res["deleted"]
        report["refused"] += res["refused"]
    return report

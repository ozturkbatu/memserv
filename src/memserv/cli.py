"""memserv command line: serve, index, search, tokens, doctor."""
from __future__ import annotations

import argparse
import json
import sys

from .auth import LOCAL_ADMIN
from .service import MemoryService, Settings


def _svc() -> MemoryService:
    return MemoryService(Settings.from_env())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="memserv", description="memserv: shared memory for agents over a Markdown store")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the HTTP/MCP server")
    sub.add_parser("index", help="rebuild the index now").add_argument("--force", action="store_true")
    s = sub.add_parser("search", help="search from the command line (local admin view)")
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=5)
    sub.add_parser("doctor", help="check configuration")
    sub.add_parser("snapshot", help="commit all changes in the store to its local git history")
    ig = sub.add_parser("ingest", help="mirror a folder of docx/pptx/xlsx/pdf/csv/md files into the store as derived notes")
    ig.add_argument("source", help="folder on disk (a sync folder, an rclone copy, an export)")
    ig.add_argument("--exclude", action="append", default=[], metavar="PATTERN",
                    help="leave out a folder or file by name or path pattern, e.g. Privat or 'HR/*'. Repeatable; remembered for later runs")
    ig.add_argument("--dest", required=True, help="store folder to write into (required; never defaults to the vault)")
    ig.add_argument("--prefix", default="", help="subfolder of the store for these notes, e.g. Projects")
    ig.add_argument("--group-depth", type=int, help="take the business/group from this folder level (1 = first folder)")
    ig.add_argument("--group", help="fixed business/group for every note")
    ig.add_argument("--visibility", default="internal", choices=["public", "internal", "private"])
    ig.add_argument("--label", default="", help="where the source lives, e.g. 'Google Drive: Projects'")
    ig.add_argument("--source-id", default="", help="stable name for the source, if its path on disk can change")
    ig.add_argument("--dry-run", action="store_true")
    on = sub.add_parser("ontology", help="list ontology notes, or confirm a proposed one (human only)")
    osub = on.add_subparsers(dest="ocmd", required=True)
    osub.add_parser("list")
    oc = osub.add_parser("confirm")
    oc.add_argument("path")
    oc.add_argument("--by", required=True, help="the person confirming")
    inf = sub.add_parser("infer", help="evidence for drafting an ontology: folders, keys, recurring names, links")
    inf.add_argument("store", help="store folder to analyse")
    inf.add_argument("--prefix", default="")
    rv = sub.add_parser("review", help="files the ingest is holding for a decision")
    rsub = rv.add_subparsers(dest="rcmd", required=True)
    for name in ("list", "decide"):
        r = rsub.add_parser(name)
        r.add_argument("--dest", required=True)
        r.add_argument("--prefix", default="")
    r.add_argument("file", help="source path, as shown by `review list`")
    r.add_argument("--action", choices=["full", "card", "skip", "note"])
    r.add_argument("--summary")
    r.add_argument("--summary-source")
    r.add_argument("--isbn", help="ISBN found by the agent, for a book whose PDF does not show one")
    r.add_argument("--clear", action="store_true", help="forget the decision for this file")
    r.add_argument("--by", help="who decided, e.g. agent or a person's name")
    pu = sub.add_parser("push", help="upload the notes `ingest` produced to a memserv server (only changes)")
    pu.add_argument("staging", help="the folder `ingest` wrote to (its --dest)")
    pu.add_argument("--prefix", required=True, help="the --prefix used at ingest")
    pu.add_argument("--server", required=True, help="e.g. https://memory.example.com")
    pu.add_argument("--token-file", required=True, help="file holding a token with the ingest permission")
    pu.add_argument("--dry-run", action="store_true")
    pu.add_argument("--allow-mass-delete", action="store_true")
    sub.add_parser("init", help="guided setup of a new instance on this machine (store, first admin, public address)")
    bk = sub.add_parser("backup", help="write a dated archive of the store and settings to a folder (run it daily; copy the folder offsite)")
    bk.add_argument("--to", required=True, help="folder for the archives (outside the store and state folders)")
    bk.add_argument("--keep", type=int, default=14, help="how many archives to keep (default 14)")
    ad = sub.add_parser("admin", help="control panel for admins: people, invite links, connected assistants")
    ad.add_argument("--reset-passphrase", metavar="EMAIL", help="sign in as an admin, then set a new passphrase for this person")
    ad.add_argument("--plain", action="store_true", help="use the simple type-an-answer panel instead of the terminal UI")
    rs = sub.add_parser("rescue", help="create or reset one admin account on this instance, for a locked-out client (needs shell access to this machine; recorded in the audit log)")
    rs.add_argument("--email", required=True)
    rs.add_argument("--name", default="Marketitive Support")
    t = sub.add_parser("token", help="manage client tokens")
    tsub = t.add_subparsers(dest="tcmd", required=True)
    c = tsub.add_parser("create")
    c.add_argument("name")
    c.add_argument("--read", nargs="*", default=["**"], help="path globs this client may read")
    c.add_argument("--write", nargs="*", default=[], help="path globs this client may write")
    c.add_argument("--max-visibility", default="internal", choices=["public", "internal", "private"])
    c.add_argument("--admin", action="store_true", help="may write protected rule files")
    c.add_argument("--ingest", action="store_true", help="may upload and delete derived (ingested) notes in bulk")
    c.add_argument("--operator", action="store_true",
                   help="may only call the update-check/update-apply endpoints; everything else is refused, "
                        "whatever --read/--write/--admin/--ingest say")
    c.add_argument("--exclusive", action="store_true",
                   help="a second write from this token while one is still in progress is refused, not queued; "
                        "for a client known to double-fire (e.g. an automation that overlapped itself before)")
    u = tsub.add_parser("update", help="change scopes of an existing token")
    u.add_argument("name")
    u.add_argument("--read", nargs="*")
    u.add_argument("--write", nargs="*")
    u.add_argument("--max-visibility", choices=["public", "internal", "private"])
    u.add_argument("--admin", choices=["yes", "no"])
    u.add_argument("--ingest", choices=["yes", "no"])
    u.add_argument("--operator", choices=["yes", "no"])
    u.add_argument("--exclusive", choices=["yes", "no"])
    u.add_argument("--email", help="the person's sign-in email")
    u.add_argument("--role", choices=["admin", "user"], help="admin may confirm the structure, invite and remove people")
    k = tsub.add_parser("revoke-connectors", help="end every ChatGPT or Claude.ai connection a person approved")
    k.add_argument("name")
    k = tsub.add_parser("connectors", help="list the connections people approved")
    k = tsub.add_parser("setup-link", help="make a one-time link for a person to choose their passphrase (send it to them in a chat)")
    k.add_argument("name")
    k = tsub.add_parser("confirm-key", help="create the person's confirm key (shown once; for the browser confirm page only)")
    k.add_argument("name")
    tsub.add_parser("list")
    tsub.add_parser("revoke").add_argument("name")
    a = ap.parse_args(argv)

    if a.cmd == "serve":
        import uvicorn
        from .server import create_app
        settings = Settings.from_env()
        svc = MemoryService(settings)
        uvicorn.run(create_app(svc, settings), host=settings.bind, port=settings.port, log_level="info",
                    server_header=False)
        return 0
    if a.cmd == "backup":
        from pathlib import Path
        from .backup import make_backup, verify
        out = make_backup(Settings.from_env(), Path(a.to), a.keep)
        print(f"{out}  ({verify(out)} notes, {out.stat().st_size // 1024} KB)")
        return 0
    if a.cmd == "init":
        from .init import run as init_run
        return init_run()
    if a.cmd == "rescue":
        from .rescue import run as rescue_run
        return rescue_run(_svc(), a.email, a.name)
    if a.cmd == "admin":
        if a.reset_passphrase or a.plain or not sys.stdin.isatty() or not sys.stdout.isatty():
            from .admin import run
            return run(_svc(), reset_passphrase_for=a.reset_passphrase)
        from .tui import run_tui
        return run_tui(_svc())
    if a.cmd == "push":
        from pathlib import Path
        from .push import PushError, push
        tok = Path(a.token_file).expanduser().read_text(encoding="utf-8").strip().splitlines()[0]
        try:
            rep = push(Path(a.staging).expanduser(), a.prefix, a.server, tok, a.dry_run, a.allow_mass_delete)
        except PushError as e:
            print(f"push stopped: {e}", file=sys.stderr)
            return 1
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if not rep["refused"] else 3
    if a.cmd == "ingest":
        from pathlib import Path
        from .ingest import ingest
        for label, val in (("SOURCE", a.source), ("--dest", a.dest)):
            if not str(val).strip():
                print(f"refused: {label} is empty (an unset shell variable?); an empty path would mean the current directory",
                      file=sys.stderr)
                return 2
        dest = Path(a.dest).expanduser()
        rep = ingest(Path(a.source).expanduser(), dest, prefix=a.prefix, group_depth=a.group_depth, group=a.group,
                     visibility=a.visibility, dry_run=a.dry_run, source_label=a.label, source_id=a.source_id,
                     exclude=tuple(a.exclude))
        print(json.dumps(rep.as_dict(), ensure_ascii=False, indent=2))
        return 0
    if a.cmd == "infer":
        from pathlib import Path
        from .infer import infer
        print(json.dumps(infer(Path(a.store).expanduser(), a.prefix), ensure_ascii=False, indent=1, default=str))
        return 0
    if a.cmd == "review":
        from pathlib import Path
        from .ingest import decide, review_queue
        if not str(a.dest).strip():
            print("refused: --dest is empty (an unset shell variable?)", file=sys.stderr)
            return 2
        dest = Path(a.dest).expanduser()
        if a.rcmd == "list":
            out = review_queue(dest, a.prefix)
        else:
            out = decide(dest, a.prefix, a.file, action=a.action, summary=a.summary,
                         summary_source=a.summary_source, by=a.by, isbn=a.isbn, clear=a.clear)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    svc = _svc()
    if a.cmd == "ontology":
        from .write import WriteError
        svc.index.sync()
        if a.ocmd == "list":
            print(json.dumps(svc.writer.ontologies(), indent=2))
            return 0
        try:
            print(json.dumps(svc.writer.confirm_ontology(a.path, a.by), indent=2))
        except WriteError as e:
            print(f"refused: {e}", file=sys.stderr)
            return 1
        return 0
    if a.cmd == "index":
        r = svc.index.sync(force=a.force)
        print(json.dumps({"added": r.added, "changed": r.changed, "removed": r.removed, **svc.index.stats()}))
    elif a.cmd == "search":
        res = svc.index.search(a.query, LOCAL_ADMIN, limit=a.limit)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif a.cmd == "doctor":
        svc.index.sync()
        print(json.dumps({"vault": str(svc.settings.vault), "state": str(svc.settings.state),
                          "bind": f"{svc.settings.bind}:{svc.settings.port}", "tokens": len(svc.tokens.list()),
                          **svc.index.stats()}, indent=2))
    elif a.cmd == "snapshot":
        print(json.dumps(svc.writer.snapshot()))
    elif a.cmd == "token":
        if a.tcmd == "create":
            tok = svc.tokens.create(a.name, a.read, a.write, a.max_visibility, a.admin, a.ingest, operator=a.operator,
                                    exclusive=a.exclusive)
            print(tok)  # shown once; only the hash is stored
            print("Store this token now; it cannot be shown again.", file=sys.stderr)
        elif a.tcmd == "update":
            adm = None if a.admin is None else a.admin == "yes"
            ing = None if a.ingest is None else a.ingest == "yes"
            op = None if a.operator is None else a.operator == "yes"
            exc = None if a.exclusive is None else a.exclusive == "yes"
            ok = svc.tokens.update(a.name, a.read, a.write, a.max_visibility, adm, ing, a.email, a.role, op, exc)
            print("updated" if ok else "no such token")
            return 0 if ok else 1
        elif a.tcmd == "connectors":
            print(json.dumps(svc.oauth.list(), indent=2))
        elif a.tcmd == "revoke-connectors":
            print(f"ended {svc.oauth.revoke(a.name)} connection(s)")
        elif a.tcmd == "setup-link":
            from .write import WriteError
            try:
                print(svc.make_setup_link(a.name))
            except WriteError as e:
                print(str(e), file=sys.stderr)
                return 1
            print("Send this link to the person in a chat. It works once and expires in 48 hours.", file=sys.stderr)
        elif a.tcmd == "confirm-key":
            key = svc.tokens.set_confirm_key(a.name)
            if key is None:
                print("no such token", file=sys.stderr)
                return 1
            print(key)  # shown once; only the hash is stored
            print("Give this key to the person only. It is for the browser confirm page, never for an agent.", file=sys.stderr)
        elif a.tcmd == "list":
            print(json.dumps(svc.tokens.list(), indent=2))
        else:
            ok = svc.tokens.revoke(a.name)
            print("revoked" if ok else "no such token")
            return 0 if ok else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

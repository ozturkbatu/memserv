"""Controlled writes: scope check, schema check, secret refusal, atomic write, local git commit, audit."""
from __future__ import annotations

import datetime as _dt
import fcntl
import json
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

from .auth import LOCAL_ADMIN as LOCAL, Principal
from .index import Index
from .notes import is_retired, sha_of, split_frontmatter
from .policy import RETIRED_WORDS

# Same lists as 00 OS/06 Scripts/vaultlint.py (a test keeps them in sync).
ENTITY = {"person", "client", "contact", "deal", "project", "invoice", "meeting", "email", "decision", "context", "research"}
DOC = {"resource", "moc", "log", "area", "idea", "blog", "daily"}
TYPES = ENTITY | DOC
ONTOLOGY = "ontology"   # not in TYPES: that list mirrors vaultlint.py; ontology notes have their own rules below
BUSINESS = {"marketitive", "20horizon", "medzeka", "7caiberlab", "personal", "administrative", "shared"}
REQUIRED = {"client": ["stage", "industry", "contact"], "contact": ["client"], "deal": ["client", "stage", "value"],
            "invoice": ["client", "project", "number", "amount", "status"], "email": ["client", "project", "thread_id"],
            "person": ["companies"], ONTOLOGY: ["version"]}
NEW_NOTE_FIELDS = ("business", "type", "status", "date")

SECRET_PATTERNS = [
    ("api key (sk-)", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}")),
    ("AWS access key", re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}")),
    ("GitHub token", re.compile(r"(?<![A-Za-z0-9])(ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("Slack token", re.compile(r"(?<![A-Za-z0-9])xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("JWT", re.compile(r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}")),
    ("memserv token", re.compile(r"(?<![A-Za-z0-9])msv_[A-Za-z0-9_-]{30,}")),
]

_write_lock = threading.Lock()
_inflight_lock = threading.Lock()
_inflight: set[str] = set()     # names of exclusive tokens with a write currently in progress


class WriteError(Exception):
    """Refused write. `code` maps to an HTTP status in the API layer."""

    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?(?![A-Za-z0-9])")
_CARD = re.compile(r"(?<![\d])(?:\d[ -]?){13,19}(?![\d])")
_TAXID = re.compile(r"(?i)(steuer[- ]?(?:id|nr|nummer)|ust[- ]?id(?:nr)?|tax[- ]?(?:id|number)|sozialversicherungsnummer)\W{0,6}[A-Z]{0,2}[\d /]{8,16}")
_EMAIL = re.compile(r"(?<![\w.])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\w])(?:\+|00)\d{1,3}[\d ()/-]{7,16}\d|(?<![\w])0\d{2,5}[ /-]\d{4,10}")


def _iban_ok(s: str) -> bool:
    s = s.replace(" ", "")
    if not 15 <= len(s) <= 34:
        return False
    r = s[4:] + s[:4]
    return int("".join(str(int(c, 36)) for c in r)) % 97 == 1


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total, alt = total + d, not alt
    return total % 10 == 0


def find_pii(text: str) -> tuple[list[str], list[str]]:
    """(refuse, warn): financial and tax identifiers are refused; email addresses and phone numbers are only flagged."""
    refuse = []
    if any(_iban_ok(m.group()) for m in _IBAN.finditer(text)):
        refuse.append("IBAN")
    if any(_luhn_ok(re.sub(r"\D", "", m.group())) for m in _CARD.finditer(text) if 13 <= len(re.sub(r"\D", "", m.group())) <= 19):
        refuse.append("card number")
    if _TAXID.search(text):
        refuse.append("tax or social-security number")
    warn = []
    if _EMAIL.search(text):
        warn.append("contains an email address")
    if _PHONE.search(text):
        warn.append("contains a phone number")
    return refuse, warn


def find_secrets(text: str) -> list[str]:
    return [name for name, rx in SECRET_PATTERNS if rx.search(text)]


def normalize_path(raw: str) -> str:
    p = raw.strip().replace("\\", "/")
    if not p or p.startswith("/") or "\x00" in p:
        raise WriteError("path must be relative and non-empty")
    parts = p.split("/")
    if any(x in ("", ".", "..") for x in parts):
        raise WriteError("path must not contain empty, '.' or '..' segments")
    if any(x.startswith(".") for x in parts):
        raise WriteError("hidden files and folders are not writable")
    if not p.endswith(".md"):
        raise WriteError("only .md notes are writable")
    return "/".join(parts)


def validate_new_note(text: str, extra_business: tuple[str, ...] = ()) -> None:
    fm, _body, ok = split_frontmatter(text)
    if not ok or not fm:
        raise WriteError("a new note needs valid YAML frontmatter")
    missing = [k for k in NEW_NOTE_FIELDS if not fm.get(k)]
    if missing:
        raise WriteError(f"frontmatter is missing: {', '.join(missing)}")
    if str(fm["type"]) not in TYPES | {ONTOLOGY}:
        raise WriteError(f"type {fm['type']!r} is not allowed; use one of {sorted(TYPES | {ONTOLOGY})}")
    allowed = BUSINESS | set(extra_business)
    if str(fm["business"]) not in allowed:
        raise WriteError(f"business {fm['business']!r} is not allowed; use one of {sorted(allowed)}")
    for key in REQUIRED.get(str(fm["type"]), []):
        if not fm.get(key):
            raise WriteError(f"type {fm['type']} requires field {key!r}")


def stamp(text: str, key: str, value: str | None) -> str:
    """Set a top-level frontmatter key to a server-chosen value, replacing any client-supplied one.
    value=None removes the key."""
    m = re.match(r"\A---\r?\n(.*?)\r?\n---", text, re.S)
    if not m:
        return text
    # drop indented continuation lines that belonged to a removed multi-line value
    out, skip = [], False
    for ln in m.group(1).splitlines():
        if re.match(rf"{re.escape(key)}\s*:", ln):
            skip = True
            continue
        if skip and (ln.startswith((" ", "\t", "- "))):
            continue
        skip = False
        out.append(ln)
    if value is not None:
        out.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
    return "---\n" + "\n".join(out) + text[m.end(1):]


class Writer:
    def __init__(self, idx: Index, audit_path: Path):
        self.idx = idx
        self.vault = idx.vault
        self.audit_path = audit_path
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)

    # ---- audit ----------------------------------------------------------
    def audit(self, who: Principal, tool: str, path: str | None, outcome: str, detail: str = "") -> None:
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "client": who.name,
               "tool": tool, "path": path, "outcome": outcome}
        if detail:
            rec["detail"] = detail[:200]
        with open(self.audit_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    # ---- write ----------------------------------------------------------
    def write_note(self, who: Principal, path: str, content: str, mode: str = "create",
                   expected_sha: str | None = None) -> dict:
        if who.exclusive:
            with _inflight_lock:
                if who.name in _inflight:
                    err = WriteError(f"a write from {who.name!r} is already in progress; try again shortly", 409)
                    self.audit(who, f"write_note:{mode}", path, f"refused:{err.code}", str(err))
                    raise err
                _inflight.add(who.name)
            try:
                return self._write_audited(who, path, content, mode, expected_sha)
            finally:
                with _inflight_lock:
                    _inflight.discard(who.name)
        return self._write_audited(who, path, content, mode, expected_sha)

    def _write_audited(self, who: Principal, path: str, content: str, mode: str, expected_sha: str | None) -> dict:
        try:
            result = self._write(who, path, content, mode, expected_sha)
        except WriteError as e:
            self.audit(who, f"write_note:{mode}", path, f"refused:{e.code}", str(e))
            raise
        self.audit(who, f"write_note:{mode}", result["path"], "ok")
        return result

    def _write(self, who: Principal, path: str, content: str, mode: str, expected_sha: str | None) -> dict:
        if mode not in ("create", "append", "replace"):
            raise WriteError("mode must be create, append or replace")
        rel = normalize_path(path)
        if not who.can_write(rel):
            raise WriteError("this token may not write to that path", 403)
        if self.idx.policy.is_protected(rel) and not who.admin:
            raise WriteError("protected path: requires an admin token", 403)
        if len(content.encode("utf-8")) > self.idx.policy.max_note_bytes:
            raise WriteError("note is too large", 413)
        hits = find_secrets(content)
        if hits:
            raise WriteError(f"refused: content looks like a secret ({', '.join(hits)}); never store credentials in memory")
        warnings: list[str] = []
        if self.idx.policy.pii_guard:
            refuse, warnings = find_pii(content)
            if refuse:
                raise WriteError(f"refused: the note contains personal or financial identifiers ({', '.join(refuse)}). "
                                 "Describe the document instead of copying these values.", 400)
        full = (self.vault / rel)
        # Resolve symlinks: the real parent must stay inside the store.
        parent = full.parent.resolve() if full.parent.exists() else None
        if parent is not None and not (parent == self.vault or self.vault in parent.parents):
            raise WriteError("path escapes the store", 403)
        if full.is_symlink():
            raise WriteError("refusing to write through a symlink", 403)

        with _write_lock, open(self._lockfile(), "w") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            exists = full.exists()
            if mode == "create":
                if exists:
                    raise WriteError("note already exists; use mode=replace with expected_sha or mode=append", 409)
                validate_new_note(content, self.idx.policy.extra_businesses)
                new_text = stamp(content, "author", who.name)  # set by the server from the token, never by the client
            else:
                if not exists:
                    raise WriteError("note does not exist; use mode=create", 404)
                current = full.read_text(encoding="utf-8")
                if mode == "append":
                    new_text = stamp(current.rstrip("\n") + "\n\n" + content.strip("\n") + "\n", "edited_by", who.name)
                else:
                    if not expected_sha:
                        raise WriteError("mode=replace requires expected_sha (from read)", 428)
                    if sha_of(current) != expected_sha:
                        raise WriteError("note changed since you read it; read again and retry", 409)
                    if split_frontmatter(current)[0]:
                        validate_new_note(content, self.idx.policy.extra_businesses)
                    new_text = stamp(content, "edited_by", who.name)
                    prior = split_frontmatter(current)[0].get("author")
                    if prior:  # authorship survives a replace, whatever the client sent
                        new_text = stamp(new_text, "author", str(prior))
            if exists:
                cur = split_frontmatter(current)[0]
                if cur.get("type") == ONTOLOGY and cur.get("status") in ("confirmed", "superseded"):
                    raise WriteError("a confirmed ontology cannot be changed through the service; write a new proposal "
                                     "(version + 1) as a new note and ask a human to confirm it", 409)
            if split_frontmatter(new_text)[0].get("type") == ONTOLOGY:
                # agents propose, humans confirm: the status is never taken from the client
                new_text = stamp(stamp(stamp(new_text, "status", "proposed"), "confirmed_by", None), "confirmed_at", None)
            if find_secrets(new_text):
                raise WriteError("refused: resulting note would contain a secret", 400)
            full.parent.mkdir(parents=True, exist_ok=True)
            tmp = full.with_name(f".{full.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(new_text, encoding="utf-8")
            os.replace(tmp, full)
        self.idx.reindex_path(rel)
        committed = self._git_commit(rel, who.name, mode)
        res = {"path": rel, "sha": sha_of(new_text), "mode": mode, "committed": committed}
        if warnings:
            res["warnings"] = warnings
        return res

    def write_notes(self, who: Principal, items: list[dict]) -> dict:
        """Write up to 50 notes in one call. Each is checked on its own; one refusal does not stop the others."""
        if len(items) > 50:
            raise WriteError("at most 50 notes per call", 413)
        results = []
        for it in items:
            path = str(it.get("path", ""))
            try:
                r = self.write_note(who, path, str(it.get("content", "")), str(it.get("mode", "create")), it.get("expected_sha"))
                results.append({"path": r["path"], "ok": True, **({"warnings": r["warnings"]} if r.get("warnings") else {})})
            except WriteError as e:
                results.append({"path": path, "ok": False, "error": str(e)})
        return {"written": sum(1 for r in results if r["ok"]), "refused": sum(1 for r in results if not r["ok"]), "results": results}

    # ---- hard delete: admin only, and only once a note is already retired ----
    def remove_note(self, who: Principal, path: str, by: str) -> dict:
        """Permanently remove a retired note. Admin only. The file is deleted and the deletion is committed to
        the store's git history, so it is still recoverable there if ever truly needed, but it leaves the live
        store (and every agent's view of it) for good."""
        if not who.admin:
            raise WriteError("hard-deleting a note requires an admin token", 403)
        rel = normalize_path(path)
        full = self.vault / rel
        if not full.is_file() or full.is_symlink():
            raise WriteError("no such note", 404)
        current = full.read_text(encoding="utf-8")
        status = split_frontmatter(current)[0].get("status")
        if not is_retired(status, RETIRED_WORDS):
            raise WriteError(f"only a retired note can be hard-deleted (this one is {status!r}); "
                             "retire it first", 409)
        with _write_lock, open(self._lockfile(), "w") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            full.unlink()
        self.idx.reindex_path(rel)
        env = {**os.environ, "GIT_AUTHOR_NAME": by, "GIT_AUTHOR_EMAIL": "memserv@localhost",
               "GIT_COMMITTER_NAME": "memserv", "GIT_COMMITTER_EMAIL": "memserv@localhost"}
        committed = False
        if self.idx.policy.git_commit and (self.vault / ".git").exists():
            try:
                subprocess.run(["git", "-C", str(self.vault), "add", "--", rel], check=True, timeout=30,
                               capture_output=True, env=env)
                subprocess.run(["git", "-C", str(self.vault), "commit", "-q", "-m",
                                f"memserv: hard-delete {rel} ({by})", "--", rel], check=True, timeout=30,
                               capture_output=True, env=env)
                committed = True
            except (subprocess.SubprocessError, OSError):
                committed = False
        self.audit(who, "remove_note", rel, "ok", f"hard-deleted by {by}")
        return {"path": rel, "deleted": True, "committed": committed}

    def retired_notes(self, who: Principal) -> list[dict]:
        """Every retired note this token can read: the candidates for an admin's hard-delete review."""
        with self.idx.conn() as c:
            rows = c.execute("SELECT path, title, business, status, date FROM notes WHERE retired=1 "
                             "ORDER BY path").fetchall()
        return [dict(r) for r in rows if who.can_read(r["path"])]

    # ---- session revert: undo the notes one session wrote, without raw commit browsing ----
    SESSION_GAP_SECONDS = 20 * 60   # a same-author commit older than this, relative to its neighbor, starts a new session

    def _git_log(self) -> list[tuple[str, str, int]]:
        """Every commit, newest first: (sha, author, epoch seconds)."""
        if not (self.vault / ".git").exists():
            return []
        r = subprocess.run(["git", "-C", str(self.vault), "log", "--format=%H\x1f%an\x1f%at"],
                           capture_output=True, text=True, timeout=60)
        out = []
        for line in r.stdout.splitlines():
            sha, author, ts = line.split("\x1f")
            out.append((sha, author, int(ts)))
        return out

    def _commit_paths(self, sha: str) -> list[str]:
        r = subprocess.run(["git", "-C", str(self.vault), "diff-tree", "--no-commit-id", "--name-only", "-r", sha],
                           capture_output=True, text=True, timeout=30)
        return [p for p in r.stdout.splitlines() if p]

    def session_commits(self, session_path: str) -> dict:
        """The session-log note's own creating commit, and the content commits (notes actually written)
        that preceded it by the same author within SESSION_GAP_SECONDS of each other. Oldest-content-first."""
        rel = normalize_path(session_path)
        log = self._git_log()
        log_idx = next((i for i, (sha, _a, _t) in enumerate(log) if rel in self._commit_paths(sha)), None)
        if log_idx is None:
            raise WriteError("no commit found for this session note", 404)
        log_sha, author, log_ts = log[log_idx]
        content = []
        prev_ts = log_ts
        for sha, a, ts in log[log_idx + 1:]:
            if a != author or prev_ts - ts > self.SESSION_GAP_SECONDS:
                break
            for p in self._commit_paths(sha):
                content.append({"sha": sha, "path": p, "author": a, "ts": ts})
            prev_ts = ts
        content.reverse()  # oldest first
        return {"log_commit": {"sha": log_sha, "path": rel, "author": author, "ts": log_ts}, "content": content}

    def revert_session(self, who: Principal, session_path: str, by: str, skip_paths: set[str] | None = None) -> dict:
        """Undo the content commits a session wrote (git revert, newest-first; nothing partial on conflict),
        and retire the session-log note itself (kept, not deleted, so the record of what happened survives)."""
        if not who.admin:
            raise WriteError("reverting a session requires an admin token", 403)
        info = self.session_commits(session_path)
        skip_paths = skip_paths or set()
        targets = [c for c in info["content"] if c["path"] not in skip_paths]
        if not targets:
            return {"reverted": [], "skipped": sorted(skip_paths), "retired_log": False, "reason": "nothing to revert"}
        run0 = lambda *a: subprocess.run(["git", "-C", str(self.vault), *a], capture_output=True, text=True, timeout=30)
        # git itself only conflicts on overlapping *context*; a plain create-then-delete patch applies cleanly
        # even if the file was heavily edited since, silently throwing that later edit away. Catch it ourselves:
        # refuse (abort the whole batch, nothing partial) if anything touched a target path after its own commit.
        for c in targets:
            latest = run0("log", "--format=%H", "-n1", "--", c["path"]).stdout.strip()
            if latest and latest != c["sha"]:
                return {"reverted": [], "retired_log": False,
                        "reason": f"{c['path']} was changed again after this session; revert it by hand"}
        env = {**os.environ, "GIT_AUTHOR_NAME": by, "GIT_AUTHOR_EMAIL": "memserv@localhost",
               "GIT_COMMITTER_NAME": "memserv", "GIT_COMMITTER_EMAIL": "memserv@localhost"}
        run = lambda *a: subprocess.run(["git", "-C", str(self.vault), *a], capture_output=True, text=True,
                                        timeout=120, env=env)
        start = run("rev-parse", "HEAD").stdout.strip()
        with _write_lock, open(self._lockfile(), "w") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            for c in reversed(targets):   # newest first: unwind in reverse order of how they were written
                r = run("revert", "--no-commit", c["sha"])
                if r.returncode != 0:
                    run("revert", "--abort")
                    run("reset", "--hard", start)
                    return {"reverted": [], "retired_log": False,
                            "reason": f"{c['path']} could not be cleanly reverted (something later changed it too); "
                                     "nothing was changed"}
            msg = f"memserv: revert session {Path(session_path).name} ({by})"
            r = run("commit", "-q", "-m", msg)
            if r.returncode != 0:
                run("reset", "--hard", start)
                return {"reverted": [], "retired_log": False, "reason": (r.stderr or "commit failed")[:200]}
        self.idx.sync(force=True)
        self.audit(who, "revert_session", session_path, "ok",
                  f"by {by}: reverted {len(targets)} note(s), skipped {len(skip_paths)}")
        retired_log = False
        try:
            text = (self.vault / normalize_path(session_path)).read_text(encoding="utf-8")
            sha = sha_of(text)
            self.write_note(who, session_path, stamp(text, "status", "retired"), mode="replace", expected_sha=sha)
            retired_log = True
        except WriteError:
            retired_log = False
        return {"reverted": [c["path"] for c in targets], "skipped": sorted(skip_paths), "retired_log": retired_log}

    # ---- bulk ingest: derived notes uploaded by an agent that converted the owner's files locally ----
    MAX_BATCH_ITEMS = 200
    MAX_BATCH_BYTES = 8_000_000

    def ingest_state(self, who: Principal, prefix: str = "") -> dict:
        """Derived notes under a prefix: path -> sha and source label. Lets the client upload only what changed."""
        self._need_ingest(who)
        self.idx.sync_if_stale()
        pre = normalize_path(prefix.rstrip("/") + "/x.md").rsplit("/", 1)[0] + "/" if prefix.strip("/") else ""
        with self.idx.conn() as c:
            rows = c.execute("SELECT path, sha, frontmatter FROM notes WHERE path LIKE ?", (pre.replace("%", "") + "%",)).fetchall()
        out = {}
        for r in rows:
            fm = json.loads(r["frontmatter"] or "{}")
            if str(fm.get("derived")).lower() == "true" and who.can_read(r["path"]):
                out[r["path"]] = {"sha": r["sha"], "source_label": fm.get("source_label")}
        return {"prefix": pre, "notes": out}

    @staticmethod
    def _need_ingest(who: Principal) -> None:
        if not who.ingest:
            raise WriteError("this token has no ingest permission", 403)

    def ingest_batch(self, who: Principal, upserts: list[dict], deletes: list[str]) -> dict:
        self._need_ingest(who)
        if len(upserts) + len(deletes) > self.MAX_BATCH_ITEMS:
            raise WriteError(f"too many items in one batch (max {self.MAX_BATCH_ITEMS})", 413)
        if sum(len(u.get("content", "").encode("utf-8")) for u in upserts) > self.MAX_BATCH_BYTES:
            raise WriteError("batch is too large", 413)
        written, unchanged, deleted, refused = [], [], [], []

        def refuse(path, why):
            refused.append({"path": path, "reason": why})

        with _write_lock, open(self._lockfile(), "w") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            for u in upserts:
                raw, content = str(u.get("path", "")), u.get("content", "")
                try:
                    rel = normalize_path(raw)
                except WriteError as e:
                    refuse(raw, str(e)); continue
                if not who.can_write(rel):
                    refuse(rel, "outside this token's write scope"); continue
                if self.idx.policy.is_protected(rel):
                    refuse(rel, "protected path"); continue
                if len(content.encode("utf-8")) > self.idx.policy.max_note_bytes:
                    refuse(rel, "note is too large"); continue
                if find_secrets(content):
                    refuse(rel, "content looks like a secret; never stored"); continue
                fm, _b, ok = split_frontmatter(content)
                if not ok or str(fm.get("derived")).lower() != "true" or not fm.get("source_label"):
                    refuse(rel, "not a derived note (needs frontmatter derived: true and source_label)"); continue
                if fm.get("type") == ONTOLOGY:
                    refuse(rel, "ontology notes go through write_note"); continue
                full = self.vault / rel
                parent = full.parent.resolve() if full.parent.exists() else None
                if full.is_symlink() or (parent is not None and not (parent == self.vault or self.vault in parent.parents)):
                    refuse(rel, "path escapes the store"); continue
                if full.exists():
                    cur_text = full.read_text(encoding="utf-8")
                    if str(split_frontmatter(cur_text)[0].get("derived")).lower() != "true":
                        refuse(rel, "a note written by a person or agent already exists here; not overwritten"); continue
                    if sha_of(cur_text) == sha_of(content):
                        unchanged.append(rel); continue
                full.parent.mkdir(parents=True, exist_ok=True)
                tmp = full.with_name(f".{full.name}.{uuid.uuid4().hex[:8]}.tmp")
                tmp.write_text(content, encoding="utf-8")
                os.replace(tmp, full)
                written.append(rel)
            for raw in deletes:
                try:
                    rel = normalize_path(raw)
                except WriteError as e:
                    refuse(raw, str(e)); continue
                full = self.vault / rel
                if not who.can_write(rel) or not full.is_file() or full.is_symlink():
                    refuse(rel, "cannot delete (scope or missing)"); continue
                if str(split_frontmatter(full.read_text(encoding="utf-8"))[0].get("derived")).lower() != "true":
                    refuse(rel, "only derived notes can be deleted this way"); continue
                full.unlink()
                deleted.append(rel)
        for rel in written + deleted:
            self.idx.reindex_path(rel)
        committed = self._git_commit_many(written + deleted, who.name, f"ingest {len(written)} written, {len(deleted)} deleted")
        self.audit(who, "ingest_batch", None, "ok", f"{len(written)} written, {len(unchanged)} unchanged, {len(deleted)} deleted, {len(refused)} refused")
        return {"written": len(written), "unchanged": len(unchanged), "deleted": len(deleted), "refused": refused,
                "committed": committed}

    def _git_commit_many(self, rels: list[str], client: str, message: str) -> bool:
        if not rels or not self.idx.policy.git_commit or not (self.vault / ".git").exists():
            return False
        env = {**os.environ, "GIT_AUTHOR_NAME": client, "GIT_AUTHOR_EMAIL": "memserv@localhost",
               "GIT_COMMITTER_NAME": "memserv", "GIT_COMMITTER_EMAIL": "memserv@localhost"}
        try:
            subprocess.run(["git", "-C", str(self.vault), "add", "-A", "--", *rels], check=True, timeout=60, capture_output=True, env=env)
            subprocess.run(["git", "-C", str(self.vault), "commit", "-q", "-m", f"memserv: {message} ({client})", "--", *rels],
                           check=True, timeout=60, capture_output=True, env=env)
            return True
        except (subprocess.SubprocessError, OSError):
            return False

    def _lockfile(self) -> Path:
        return self.audit_path.parent / "write.lock"

    def _git_commit(self, rel: str, client: str, mode: str) -> bool:
        if not self.idx.policy.git_commit or not (self.vault / ".git").exists():
            return False
        env = {**os.environ, "GIT_AUTHOR_NAME": client, "GIT_AUTHOR_EMAIL": "memserv@localhost",
               "GIT_COMMITTER_NAME": "memserv", "GIT_COMMITTER_EMAIL": "memserv@localhost"}
        try:
            subprocess.run(["git", "-C", str(self.vault), "add", "--", rel], check=True, timeout=30,
                           capture_output=True, env=env)
            subprocess.run(["git", "-C", str(self.vault), "commit", "-q", "-m", f"memserv: {mode} {rel} ({client})",
                            "--", rel], check=True, timeout=30, capture_output=True, env=env)
            return True
        except (subprocess.SubprocessError, OSError):
            return False

    # ---- ontology confirmation (human only: reachable from the CLI on the host, not from MCP or REST) ----
    def ontologies(self) -> list[dict]:
        with self.idx.conn() as c:
            rows = c.execute("SELECT path, business, status, visibility, frontmatter FROM notes WHERE type = ?",
                             (ONTOLOGY,)).fetchall()
        out = []
        for r in rows:
            fm = json.loads(r["frontmatter"] or "{}")
            try:
                version = int(fm.get("version", 0))
            except (TypeError, ValueError):
                version = 0
            out.append({"path": r["path"], "business": r["business"], "status": fm.get("status", r["status"]),
                        "version": version, "visibility": r["visibility"], "confirmed_by": fm.get("confirmed_by"),
                        "confirmed_at": fm.get("confirmed_at")})
        return sorted(out, key=lambda o: (o["business"] or "", -o["version"]))

    def confirm_ontology(self, path: str, by: str) -> dict:
        by = (by or "").strip()
        if not by:
            raise WriteError("confirming needs the name of the person who confirms")
        rel = normalize_path(path)
        self.idx.sync_if_stale()
        known = {o["path"]: o for o in self.ontologies()}
        target = known.get(rel)
        if target is None:
            raise WriteError("that note is not an ontology", 404)
        if target["status"] != "proposed":
            raise WriteError(f"only a proposed ontology can be confirmed (this one is {target['status']})", 409)
        same = [o for o in known.values() if o["business"] == target["business"] and o["path"] != rel]
        newest = max((o["version"] for o in same if o["status"] in ("confirmed", "superseded")), default=0)
        if target["version"] <= newest:
            raise WriteError(f"version {target['version']} is not newer than the confirmed version {newest}", 409)
        today = _dt.date.today().isoformat()
        changed = []
        with _write_lock, open(self._lockfile(), "w") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            stem = Path(rel).name.removesuffix(".md")
            for o in same:
                if o["status"] == "confirmed":
                    f = self.vault / o["path"]
                    f.write_text(stamp(stamp(f.read_text(encoding="utf-8"), "status", "superseded"),
                                       "superseded_by", stem), encoding="utf-8")
                    changed.append(o["path"])
            f = self.vault / rel
            text = f.read_text(encoding="utf-8")
            f.write_text(stamp(stamp(stamp(text, "status", "confirmed"), "confirmed_by", by), "confirmed_at", today),
                         encoding="utf-8")
            changed.append(rel)
        for p in changed:
            self.idx.reindex_path(p)
            self._git_commit(p, by, "confirm ontology")
        self.audit(LOCAL, "confirm_ontology", rel, "ok", f"by {by}")
        section = re.search(r"## Open questions.*?(?=\n## |\Z)", text, re.S)
        open_q = len([ln for ln in (section.group(0).splitlines() if section else [])
                      if re.match(r"\s*\d+\.", ln) and "~~" not in ln])
        return {"path": rel, "business": target["business"], "version": target["version"], "confirmed_by": by,
                "superseded": changed[:-1], "open_questions_left": open_q}

    def snapshot(self, message: str = "memserv: snapshot") -> dict:
        """Commit every change in the store (including edits that arrived via sync). No-op if clean."""
        if not (self.vault / ".git").exists():
            return {"committed": False, "reason": "store is not a git repo"}
        env = {**os.environ, "GIT_AUTHOR_NAME": "memserv", "GIT_AUTHOR_EMAIL": "memserv@localhost",
               "GIT_COMMITTER_NAME": "memserv", "GIT_COMMITTER_EMAIL": "memserv@localhost"}
        with _write_lock, open(self._lockfile(), "w") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            run = lambda *a: subprocess.run(["git", "-C", str(self.vault), *a], capture_output=True, text=True,
                                            timeout=300, env=env)
            run("add", "-A")
            if run("diff", "--cached", "--quiet").returncode == 0:
                return {"committed": False, "reason": "no changes"}
            r = run("commit", "-q", "-m", message)
            return {"committed": r.returncode == 0, "reason": (r.stderr or "")[:200]}

    # ---- session log ----------------------------------------------------
    def log_session(self, who: Principal, harness: str, title: str, summary: str, business: str,
                    client: str | None = None) -> dict:
        allowed = BUSINESS | set(self.idx.policy.extra_businesses)   # same names write_note accepts
        if business not in allowed:
            raise WriteError(f"business must be one of {sorted(allowed)}")
        today = _dt.date.today().isoformat()
        safe = re.sub(r"[^\w .-]", "", title, flags=re.UNICODE)
        safe = re.sub(r"\.{2,}", ".", safe).strip(" .")[:80] or "session"
        sid = uuid.uuid4().hex[:8]
        rel = f"00 OS/04 Sessions/{today} - {business} - {safe} [{sid}].md"
        fm = ["---", f"business: {business}", "type: log", "status: done", f"date: {today}",
              f"source: {harness}", "tags: []"]
        if client:
            fm.append(f"client: {json.dumps(client)}")
        fm.append("---")
        text = "\n".join(fm) + f"\n\n# {safe}\n\n{summary.strip()}\n"
        return self.write_note(who, rel, text, mode="create")

"""SQLite index over the Markdown store: notes, FTS5 search, link edges, feedback."""
from __future__ import annotations

import hashlib
import math
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .auth import Principal
from .notes import ParsedNote, fold, is_retired, parse_note
from .policy import RETIRED_WORDS, Policy

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  path TEXT UNIQUE NOT NULL,
  uid TEXT NOT NULL,
  title TEXT NOT NULL,
  business TEXT, type TEXT, status TEXT, date TEXT,
  visibility TEXT NOT NULL,
  retired INTEGER NOT NULL DEFAULT 0,
  rank_factor REAL NOT NULL DEFAULT 1.0,
  mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL, sha TEXT NOT NULL,
  fm_ok INTEGER NOT NULL DEFAULT 1,
  body TEXT NOT NULL,
  frontmatter TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
  title, path, body, tokenize = "unicode61 remove_diacritics 2"
);
CREATE TABLE IF NOT EXISTS edges (
  src TEXT NOT NULL, kind TEXT NOT NULL, raw TEXT NOT NULL, dst TEXT
);
CREATE INDEX IF NOT EXISTS edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst);
CREATE TABLE IF NOT EXISTS feedback (
  path TEXT NOT NULL, verdict TEXT NOT NULL, client TEXT NOT NULL, session TEXT, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

STOPWORDS = frozenset("""
a an and are as at be by do does did done for from how i in is it of on or the this that to was were we what when where which who why with
can could should would will have has had about into your our my me you so if then than there here not no yes any all tell show find get give
und der die das ein eine ist im in von zu mit für auf wie was wer wo wann warum wir ich
ve bir bu şu o ile için da de mi mı mu mü ne nasıl neden kim hangi nerede
""".split())

TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


def tokenize(query: str) -> list[str]:
    out = []
    for t in TOKEN_RE.findall(fold(query)):
        if len(t) > 1 and t not in STOPWORDS and t not in out:
            out.append(t)
    return out


@dataclass
class SyncResult:
    added: int = 0
    changed: int = 0
    removed: int = 0

    @property
    def dirty(self) -> bool:
        return bool(self.added or self.changed or self.removed)


class Index:
    def __init__(self, vault: Path, db_path: Path, policy: Policy):
        self.vault = Path(vault).resolve()
        self.db_path = Path(db_path)
        self.policy = policy
        self._sync_lock = threading.Lock()
        self._last_sync = 0.0
        self.version = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def conn(self):
        c = sqlite3.connect(self.db_path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        try:
            yield c
            c.commit()
        finally:
            c.close()

    # ---- scanning -------------------------------------------------------
    def _walk(self):
        skip = set(self.policy.exclude_dirs)
        for root, dirs, files in os.walk(self.vault):
            dirs[:] = [d for d in dirs if d not in skip and not d.startswith(".")]
            for name in files:
                if name.endswith(".md") and not name.startswith("."):
                    full = Path(root) / name
                    if full.is_symlink():
                        continue
                    yield full

    def _uid_for(self, parsed: ParsedNote) -> str:
        if parsed.uid:
            return parsed.uid
        return "p-" + hashlib.sha1(parsed.path.encode("utf-8")).hexdigest()[:12]

    def sync(self, force: bool = False) -> SyncResult:
        """Bring the index in line with the files on disk."""
        res = SyncResult()
        with self._sync_lock, self.conn() as c:
            known = {r["path"]: (r["mtime_ns"], r["size"]) for r in c.execute("SELECT path, mtime_ns, size FROM notes")}
            seen = set()
            for full in self._walk():
                rel = full.relative_to(self.vault).as_posix()
                seen.add(rel)
                st = full.stat()
                if not force and known.get(rel) == (st.st_mtime_ns, st.st_size):
                    continue
                try:
                    text = full.read_text(encoding="utf-8")
                except (UnicodeDecodeError, OSError):
                    continue
                self._upsert(c, parse_note(rel, text), st.st_mtime_ns, st.st_size, rel in known)
                res.changed += rel in known
                res.added += rel not in known
            for rel in set(known) - seen:
                self._delete(c, rel)
                res.removed += 1
            if res.dirty or force:
                self._resolve_edges(c)
                self.version += 1
        self._last_sync = time.monotonic()
        return res

    def sync_if_stale(self, max_age: float = 2.0) -> None:
        if time.monotonic() - self._last_sync > max_age:
            self.sync()

    def reindex_path(self, rel: str) -> None:
        """Re-read one file right after a write, without a full walk."""
        full = self.vault / rel
        with self._sync_lock, self.conn() as c:
            if not full.exists():
                self._delete(c, rel)
            else:
                st = full.stat()
                exists = c.execute("SELECT 1 FROM notes WHERE path=?", (rel,)).fetchone() is not None
                self._upsert(c, parse_note(rel, full.read_text(encoding="utf-8")), st.st_mtime_ns, st.st_size, exists)
            self._resolve_edges(c)
            self.version += 1

    def _upsert(self, c, p: ParsedNote, mtime_ns: int, size: int, exists: bool) -> None:
        import json
        vis = self.policy.visibility_for(p.path, p.frontmatter.get("visibility"))
        row = (self._uid_for(p), p.title, self.policy.group_for(p.path, p.business), p.type, p.status, p.date, vis,
               int(is_retired(p.status, RETIRED_WORDS)), self.policy.rank_factor(p.path),
               mtime_ns, size, p.sha, int(p.fm_ok), p.body, json.dumps(p.frontmatter, ensure_ascii=False))
        if exists:
            c.execute("""UPDATE notes SET uid=?, title=?, business=?, type=?, status=?, date=?, visibility=?,
                         retired=?, rank_factor=?, mtime_ns=?, size=?, sha=?, fm_ok=?, body=?, frontmatter=?
                         WHERE path=?""", row + (p.path,))
            rid = c.execute("SELECT id FROM notes WHERE path=?", (p.path,)).fetchone()["id"]
            c.execute("DELETE FROM fts WHERE rowid=?", (rid,))
        else:
            cur = c.execute("""INSERT INTO notes(uid,title,business,type,status,date,visibility,retired,rank_factor,
                               mtime_ns,size,sha,fm_ok,body,frontmatter,path) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            row + (p.path,))
            rid = cur.lastrowid
        c.execute("INSERT INTO fts(rowid,title,path,body) VALUES (?,?,?,?)",
                  (rid, fold(p.title), fold(p.path), fold(p.body)))
        c.execute("DELETE FROM edges WHERE src=?", (p.path,))
        c.executemany("INSERT INTO edges(src,kind,raw,dst) VALUES (?,?,?,NULL)",
                      [(p.path, kind, raw) for raw, kind in p.links])

    def _delete(self, c, rel: str) -> None:
        row = c.execute("SELECT id FROM notes WHERE path=?", (rel,)).fetchone()
        if row:
            c.execute("DELETE FROM fts WHERE rowid=?", (row["id"],))
        c.execute("DELETE FROM notes WHERE path=?", (rel,))
        c.execute("DELETE FROM edges WHERE src=?", (rel,))

    def _resolve_edges(self, c) -> None:
        paths = [r["path"] for r in c.execute("SELECT path FROM notes")]
        by_full = {p.lower().removesuffix(".md"): p for p in paths}
        by_stem: dict[str, list[str]] = {}
        for p in paths:
            by_stem.setdefault(p.rsplit("/", 1)[-1].lower().removesuffix(".md"), []).append(p)
        updates = []
        for r in c.execute("SELECT rowid, raw FROM edges"):
            raw = r["raw"].strip().removesuffix(".md").lstrip("/").lower()
            dst = by_full.get(raw)
            if dst is None:
                cand = by_stem.get(raw.rsplit("/", 1)[-1], [])
                if "/" in raw:
                    tail = [p for p in cand if p.lower().removesuffix(".md").endswith(raw)]
                    cand = tail
                dst = cand[0] if len(cand) == 1 else None
            updates.append((dst, r["rowid"]))
        c.executemany("UPDATE edges SET dst=? WHERE rowid=?", updates)

    # ---- reading --------------------------------------------------------
    def get(self, path: str) -> sqlite3.Row | None:
        with self.conn() as c:
            return c.execute("SELECT * FROM notes WHERE path=?", (path,)).fetchone()

    def visible(self, row, who: Principal) -> bool:
        return row is not None and who.can_read(row["path"]) and who.sees(row["visibility"])

    def stats(self, who: Principal | None = None) -> dict:
        with self.conn() as c:
            n = c.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
            e = c.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
            r = c.execute("SELECT COUNT(*) FROM edges WHERE dst IS NOT NULL").fetchone()[0]
        return {"notes": n, "edges": e, "resolved_edges": r, "version": self.version}

    # ---- search ---------------------------------------------------------
    def search(self, query: str, who: Principal, limit: int = 8, business: str | None = None,
               type: str | None = None, include_retired: bool = False) -> dict:
        self.sync_if_stale()
        tokens = tokenize(query)
        if not tokens:
            return {"query": query, "results": [], "abstained": True, "reason": "no searchable terms"}
        limit = max(1, min(limit, 50))
        tokens = self._most_informative(tokens, 8)
        n = len(tokens)
        need = max(1, math.ceil(0.6 * n))  # never relax below ~60% of the terms: nonsense must abstain
        rows, mode = [], "and"
        for k in range(n, need - 1, -1):
            best: dict[str, sqlite3.Row] = {}
            for sub in self._subsets(tokens, k):
                for r in self._match(list(sub), business, type, include_retired, fetch=limit * 8):
                    if not (who.can_read(r["path"]) and who.sees(r["visibility"])):
                        continue
                    if r["path"] not in best or r["bm25"] < best[r["path"]]["bm25"]:
                        best[r["path"]] = r
            if best:
                rows = list(best.values())
                mode = "and" if k == n else f"relaxed:{k}/{n}"
                break
        # A note whose whole title is named in the query is always a candidate, even if the step-down above
        # stopped at a level it did not reach (e.g. "ontology entity model client deal" -> "Ontology").
        by_path = {r["path"]: r for r in rows}
        for r in self._title_hits(tokens, business, type, include_retired):
            if r["path"] not in by_path and who.can_read(r["path"]) and who.sees(r["visibility"]):
                by_path[r["path"]] = r
        rows = list(by_path.values())
        qset = set(tokens)
        results = []
        for r in rows:
            cov = self._coverage(tokens, r)
            boost = self.policy.title_match_boost if self._names_in(r, qset) else 1.0
            score = ((-r["bm25"]) * r["rank_factor"] * (0.5 + 0.5 * cov) * boost
                     * self.policy.type_factors.get(r["type"] or "", 1.0))
            results.append({
                "path": r["path"], "uid": r["uid"], "title": r["title"], "business": r["business"],
                "type": r["type"], "status": r["status"], "date": r["date"], "visibility": r["visibility"],
                "score": round(score, 4), "coverage": round(cov, 2),
                "missing_terms": [t for t in tokens if t not in fold(r["title"] + " " + r["path"] + " " + r["body"])],
                "snippet": self._snippet(r["body"], tokens),
            })
        results.sort(key=lambda x: -x["score"])
        results = self._group_parts(results, rows)[:limit]
        if not results:
            return {"query": query, "results": [], "abstained": True, "reason": "no matching notes"}
        return {"query": query, "results": results, "abstained": False, "match_mode": mode,
                "confidence": "high" if mode == "and" else "low"}

    @staticmethod
    def _group_parts(results: list[dict], rows) -> list[dict]:
        """A long document split into part notes is one search result: its best hit, plus the other matching parts."""
        import json
        parent: dict[str, str] = {}
        for r in rows:
            if "part_of" in r["frontmatter"]:
                p = json.loads(r["frontmatter"]).get("part_of")
                if isinstance(p, str):
                    parent[r["path"]] = p
        out: list[dict] = []
        seen: dict[str, dict] = {}
        for res in results:
            doc = parent.get(res["path"], res["path"])
            first = seen.get(doc)
            if first is None:
                if res["path"] in parent:
                    res["document"] = doc
                seen[doc] = res
                out.append(res)
            elif res["path"] != doc and len(first.setdefault("more_parts", [])) < 5:
                first["more_parts"].append(res["path"])
        return out

    def _df(self, token: str) -> int:
        expr = f'"{token}"*' if len(token) >= 4 else f'"{token}"'
        with self.conn() as c:
            try:
                return c.execute("SELECT COUNT(*) FROM fts WHERE fts MATCH ?", (expr,)).fetchone()[0]
            except sqlite3.OperationalError:
                return 0

    def _most_informative(self, tokens: list[str], keep: int) -> list[str]:
        """Order tokens rarest first (highest IDF) and keep at most `keep`."""
        return sorted(tokens, key=self._df)[:keep]

    def _subsets(self, tokens: list[str], k: int):
        """All k-sized token subsets, most informative (rarest) first, capped."""
        from itertools import combinations, islice
        with self.conn() as c:
            n_docs = c.execute("SELECT COUNT(*) FROM notes").fetchone()[0] + 1
        idf = {t: math.log(n_docs / (self._df(t) + 1)) for t in tokens}
        subs = sorted(combinations(tokens, k), key=lambda s: -sum(idf[t] for t in s))
        return list(islice(subs, 24))

    def _title_hits(self, tokens, business, type_, include_retired):
        out = []
        for t in tokens:
            expr = f'{{title path}} : "{t}"*' if len(t) >= 4 else f'{{title path}} : "{t}"'
            out += self._run(expr, business, type_, include_retired, fetch=20)
        qset = set(tokens)
        return [r for r in out if self._names_in(r, qset)]

    @staticmethod
    def _names_in(r, qset: set[str]) -> bool:
        """True when the whole title, or the whole file name, is made of query terms."""
        for name in (r["title"], r["path"].rsplit("/", 1)[-1].removesuffix(".md")):
            toks = tokenize(name)
            if toks and set(toks) <= qset:
                return True
        return False

    def _match(self, tokens, business, type_, include_retired, fetch):
        parts = [f'"{t}"*' if len(t) >= 4 else f'"{t}"' for t in tokens]
        return self._run(" AND ".join(parts), business, type_, include_retired, fetch)

    def _run(self, expr, business, type_, include_retired, fetch):
        sql = ("SELECT n.*, bm25(fts, 6.0, 2.0, 1.0) AS bm25 FROM fts JOIN notes n ON n.id = fts.rowid "
               "WHERE fts MATCH ?")
        args: list = [expr]
        if not include_retired:
            sql += " AND n.retired = 0"
        if business:
            sql += " AND n.business = ?"
            args.append(business)
        if type_:
            sql += " AND n.type = ?"
            args.append(type_)
        sql += " ORDER BY bm25 LIMIT ?"
        args.append(fetch)
        with self.conn() as c:
            try:
                return c.execute(sql, args).fetchall()
            except sqlite3.OperationalError:
                return []

    @staticmethod
    def _coverage(tokens, row) -> float:
        hay = fold(row["title"] + " " + row["path"] + " " + row["body"])
        hit = sum(1 for t in tokens if t in hay)
        return hit / len(tokens)

    @staticmethod
    def _snippet(body: str, tokens, width: int = 110) -> str:
        low = fold(body)
        pos = min((i for i in (low.find(t) for t in tokens) if i >= 0), default=0)
        start = max(0, pos - width // 2)
        s = body[start:start + width * 2].replace("\n", " ").strip()
        return ("…" if start else "") + re.sub(r"\s+", " ", s)

    # ---- feedback -------------------------------------------------------
    def add_feedback(self, path: str, verdict: str, client: str, session: str | None) -> None:
        if verdict not in ("ok", "wrong", "stale"):
            raise ValueError("verdict must be ok, wrong or stale")
        with self.conn() as c:
            c.execute("INSERT INTO feedback(path,verdict,client,session,at) VALUES (?,?,?,?,?)",
                      (path, verdict, client, session, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))

    def feedback_summary(self, only_flagged: bool = True) -> list[dict]:
        with self.conn() as c:
            rows = c.execute("""SELECT path,
                SUM(verdict='ok') ok, SUM(verdict='wrong') wrong, SUM(verdict='stale') stale
                FROM feedback GROUP BY path""").fetchall()
        out = [dict(r) for r in rows]
        if only_flagged:
            out = [r for r in out if r["wrong"] + r["stale"] > r["ok"]]
        return out

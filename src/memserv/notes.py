"""Parse Markdown notes: frontmatter, title, wikilinks, text folding for search."""
from __future__ import annotations

import datetime as _dt
import hashlib
import re
from dataclasses import dataclass, field

import yaml

FM_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
WIKI_RE = re.compile(r"!?\[\[([^\]|#\\\n]+)(?:#[^\]|\n]*)?(?:\|[^\]\n]*)?\]\]")
CODE_RE = re.compile(r"```.*?```|~~~.*?~~~|`[^`\n]*`", re.S)
H1_RE = re.compile(r"^#\s+(.+?)\s*$", re.M)

# Frontmatter fields whose wikilinks become typed graph edges.
RELATION_FIELDS = (
    "client", "project", "companies", "processes", "people", "feeds",
    "research", "superseded_by", "supersedes",
)

_FOLD = str.maketrans({
    "ı": "i", "İ": "i", "ğ": "g", "Ğ": "g", "ş": "s", "Ş": "s", "ç": "c", "Ç": "c",
    "ö": "o", "Ö": "o", "ü": "u", "Ü": "u", "ä": "a", "Ä": "a", "ß": "s",
})


def fold(text: str) -> str:
    """Lowercase and map Turkish/German letters 1:1 so offsets stay valid."""
    return text.translate(_FOLD).lower()


def _jsonable(v):
    if isinstance(v, (_dt.date, _dt.datetime)):
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_jsonable(x) for x in v]
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return str(v)


def split_frontmatter(text: str) -> tuple[dict, str, bool]:
    """Return (frontmatter, body, ok). ok is False if a frontmatter block was malformed."""
    m = FM_RE.match(text)
    if not m:
        return {}, text, True
    try:
        data = yaml.safe_load(m.group(1))
    except yaml.YAMLError:
        return {}, text[m.end():], False
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return {}, text[m.end():], False
    return _jsonable(data), text[m.end():], True


def extract_links(text: str) -> list[str]:
    """Wikilink targets in prose, ignoring code spans and fences."""
    clean = CODE_RE.sub(" ", text)
    return [m.group(1).strip() for m in WIKI_RE.finditer(clean) if m.group(1).strip()]


def sha_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class ParsedNote:
    path: str
    title: str
    frontmatter: dict
    body: str
    fm_ok: bool
    links: list[tuple[str, str]] = field(default_factory=list)  # (raw target, kind)
    sha: str = ""

    @property
    def business(self) -> str | None:
        return _str(self.frontmatter.get("business"))

    @property
    def type(self) -> str | None:
        return _str(self.frontmatter.get("type"))

    @property
    def status(self) -> str | None:
        return _str(self.frontmatter.get("status"))

    @property
    def date(self) -> str | None:
        return _str(self.frontmatter.get("date"))

    @property
    def uid(self) -> str | None:
        return _str(self.frontmatter.get("uid"))


def _str(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, list):
        return ", ".join(str(x) for x in v) or None
    s = str(v).strip()
    return s or None


def parse_note(path: str, text: str) -> ParsedNote:
    fm, body, ok = split_frontmatter(text)
    h1 = H1_RE.search(CODE_RE.sub(" ", body))
    title = h1.group(1) if h1 else path.rsplit("/", 1)[-1].removesuffix(".md")
    links: list[tuple[str, str]] = [(t, "wikilink") for t in extract_links(body)]
    for key in RELATION_FIELDS:
        val = fm.get(key)
        vals = val if isinstance(val, list) else [val]
        for item in vals:
            if isinstance(item, str):
                for m in WIKI_RE.finditer(item):
                    links.append((m.group(1).strip(), key))
    return ParsedNote(path=path, title=title, frontmatter=fm, body=body, fm_ok=ok,
                      links=links, sha=sha_of(text))


def is_retired(status: str | None, retired_words) -> bool:
    if not status:
        return False
    first = fold(status.split()[0]) if status.split() else ""
    return first in {fold(w) for w in retired_words}

"""File-based ingest: mirror a folder of office documents into the store as derived Markdown.

The source (a Drive/OneDrive/Dropbox sync folder, an rclone copy, an export) stays the source of truth.
Every output note is a derived, read-only mirror: generated frontmatter, converted text, inferred links.
No credentials are handled here; getting files onto disk is the agent's job.
Converters use only the standard library, except PDF text which needs the optional `pypdf`.
"""
from __future__ import annotations

import csv
import datetime as _dt
import fnmatch
import gzip
import hashlib
import io
import json
import os
import re
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree as ET

import yaml

from .notes import fold
from .write import find_secrets

MAX_TABLE_ROWS = 100       # rows kept per sheet / CSV
MAX_CELL = 200             # characters kept per cell
MAX_BYTES = 25_000_000     # sources above this are mirrored as metadata stubs
MAX_PDF_BYTES = 300_000_000  # PDFs get a higher limit: a large book still only needs a card
BOOK_MIN_PAGES = 50        # an ISBN in a shorter PDF is more likely a citation or a chapter
LONG_PDF_PAGES = 100       # longer PDFs without an ISBN wait for a decision: book card or full text
CONVERTER_VERSION = 5      # bump when conversion output changes, so unchanged files are converted again
MIN_TITLE_LEN = 12         # a title must be this long, and more than one word, to be matched in running text
PART_CHARS = 50_000        # documents longer than this are split into part notes
TEXT_EXT = {".md", ".markdown", ".txt"}
SKIP_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}
SKIP_PREFIX = ("~$", ".~", ".")  # lock files, hidden files
# Folders that hold tooling, not knowledge. A folder with a pyvenv.cfg is a Python environment whatever its name.
JUNK_DIRS = {"node_modules", "__pycache__", "venv", "virtualenv", "site-packages", "dist-packages", "vendor", "__macosx"}


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _excluded(rel: str, patterns: tuple[str, ...]) -> bool:
    """A pattern matches a path (`HR/*`), or any single name along it (`Privat`). Case-insensitive."""
    low = rel.lower()
    parts = low.split("/")
    return any(fnmatch.fnmatchcase(low, p.lower()) or any(fnmatch.fnmatchcase(x, p.lower()) for x in parts) for p in patterns)


def _walk(source: Path, rep: "Report", exclude: tuple[str, ...] = ()) -> list[Path]:
    out: list[Path] = []

    def fail(e: OSError):  # a folder we cannot list would look like a folder full of deleted files
        raise SystemExit(f"cannot list {e.filename} ({type(e).__name__}); nothing was changed")

    for root, dirs, names in os.walk(source, onerror=fail):
        here = Path(root)
        keep = []
        for d in sorted(dirs):
            sub_ = here / d
            if d.startswith(".") or sub_.is_symlink():
                continue
            if d.lower() in JUNK_DIRS or d.lower().endswith((".dist-info", ".egg-info")) or (sub_ / "pyvenv.cfg").exists():
                rep.skipped_folders.append(sub_.relative_to(source).as_posix())
                continue
            if exclude and _excluded(sub_.relative_to(source).as_posix(), exclude):
                rep.excluded.append(sub_.relative_to(source).as_posix())
                continue
            keep.append(d)
        dirs[:] = keep
        for f in names:
            fp = here / f
            if f.startswith(SKIP_PREFIX) or f in SKIP_NAMES or fp.is_symlink():
                continue
            if exclude and _excluded(fp.relative_to(source).as_posix(), exclude):
                rep.excluded.append(fp.relative_to(source).as_posix())
                continue
            out.append(fp)
    return sorted(out)

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}


class Skip(Exception):
    """File was read and has nothing to convert (scanned, empty). Deterministic for this content."""


class Unreadable(Exception):
    """File could not be read or parsed this time. An existing note for it is kept."""


class NeedsJavascript(Exception):
    """HTML whose content only exists after scripts run."""


@dataclass
class Converted:
    body: str
    conversion: str            # full | table-summary | stub
    note: str = ""             # why it is partial, if it is


# ---------------------------------------------------------------- converters

# A sheet with any of these in a column name is mirrored as schema only: column names and row count, no values.
PERSONAL_COL = re.compile(
    r"e-?mail|phone|mobil|telefon|telefax|full\s?name|first\s?name|last\s?name|vorname|nachname|surname|"
    r"linkedin|instagram|facebook|twitter|iban|birth|geburt|soyad|telefonnummer", re.I)


def _is_personal(rows: list[list[str]]) -> bool:
    # The header is not always the first row (title rows come first), but it is the first row with two or more
    # filled cells. Only the header is judged: a value such as "Instagram" in a channel column is not a handle column.
    for r in rows[:5]:
        if sum(1 for c in r if str(c).strip()) >= 2:
            return any(PERSONAL_COL.search(c) and len(c) < 60 for c in r)
    return False


def _cell(v: str) -> str:
    v = re.sub(r"\s+", " ", v or "").strip().replace("|", "\\|")
    return v if len(v) <= MAX_CELL else v[: MAX_CELL - 1] + "…"


def _table(rows: list[list[str]], total: int | None = None) -> str:
    if not rows:
        return "_(empty)_\n"
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    head, rest = rows[0], rows[1:]
    out = ["| " + " | ".join(_cell(c) for c in head) + " |", "|" + " --- |" * width]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rest]
    return "\n".join(out) + "\n"


def _sheet_md(name: str, rows: list[list[str]], total: int | None = None) -> tuple[str, bool]:
    n = total if total is not None else len(rows)
    cut = n > MAX_TABLE_ROWS + 1
    if _is_personal(rows):
        cols = ", ".join(_cell(c) for c in rows[0] if c)
        return (f"## {name}\n\n{max(n - 1, 0)} data rows. Values not mirrored: the sheet appears to contain personal data."
                f"\n\nColumns: {cols}\n"), True
    shown = rows[: MAX_TABLE_ROWS + 1]
    head = f"## {name}\n\n{max(n - 1, 0)} data rows" + (f"; first {MAX_TABLE_ROWS} shown" if cut else "")
    return head + ".\n\n" + _table(shown), cut


def conv_text(data: bytes, _p: Path) -> Converted:
    return Converted(data.decode("utf-8", errors="replace").strip() + "\n", "full")


def conv_csv(data: bytes, p: Path) -> Converted:
    text = data.decode("utf-8-sig", errors="replace")
    dialect = csv.excel_tab if p.suffix.lower() == ".tsv" else None
    if dialect is None:
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
    rows = []
    for i, r in enumerate(csv.reader(io.StringIO(text), dialect)):
        rows.append(r)
        if i > MAX_TABLE_ROWS + 5000:  # count lazily beyond the cap
            break
    total = text.count("\n")
    md, cut = _sheet_md("Table", rows)
    return Converted(md, "table-summary" if cut else "full",
                     f"personal data: values not mirrored" if _is_personal(rows) else
                     f"first {MAX_TABLE_ROWS} of about {total} rows" if cut else "")


def _read(z: zipfile.ZipFile, name: str) -> ET.Element:
    return ET.fromstring(z.read(name))


def conv_docx(data: bytes, _p: Path) -> Converted:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = _read(z, "word/document.xml")
        styles = {}
        if "word/styles.xml" in z.namelist():
            for st in _read(z, "word/styles.xml").iterfind("w:style", NS):
                n = st.find("w:name", NS)
                if n is not None:
                    styles[st.get(f"{{{NS['w']}}}styleId")] = n.get(f"{{{NS['w']}}}val", "")

    def para(p) -> str:
        parts = []
        for el in p.iter():
            tag = el.tag.rsplit("}", 1)[-1]
            if tag == "t":
                parts.append(el.text or "")
            elif tag == "tab":
                parts.append(" ")
            elif tag in ("br", "cr"):
                parts.append("\n")
        return "".join(parts).strip()

    def style_of(p) -> str:
        s = p.find("w:pPr/w:pStyle", NS)
        return styles.get(s.get(f"{{{NS['w']}}}val"), "") if s is not None else ""

    out: list[str] = []
    for el in root.find("w:body", NS):
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            t = para(el)
            if not t:
                continue
            st = style_of(el).lower()
            m = re.match(r"heading (\d)", st)
            if st == "title":
                out.append(f"# {t}")
            elif m:
                out.append("#" * min(int(m.group(1)) + 1, 6) + " " + t)
            elif "list" in st:
                out.append(f"- {t}")
            else:
                out.append(t)
        elif tag == "tbl":
            rows = [[" ".join(para(p) for p in c.iterfind("w:p", NS)) for c in tr.iterfind("w:tc", NS)]
                    for tr in el.iterfind("w:tr", NS)]
            if rows:
                out.append(_table(rows[: MAX_TABLE_ROWS + 1]).rstrip())
    if not out:
        raise Skip("no text found")
    return Converted("\n\n".join(out) + "\n", "full")


def conv_pptx(data: bytes, _p: Path) -> Converted:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        slides = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                        key=lambda n: int(re.findall(r"\d+", n)[-1]))
        out = []
        for i, name in enumerate(slides, 1):
            root = _read(z, name)
            paras = []
            for p in root.iter(f"{{{NS['a']}}}p"):
                t = "".join(x.text or "" for x in p.iter(f"{{{NS['a']}}}t")).strip()
                if t:
                    paras.append(t)
            notes = ""
            rel = f"ppt/slides/_rels/slide{i}.xml.rels"
            # notes are optional; a missing rel just means no notes
            if rel in z.namelist():
                for r in _read(z, rel):
                    tgt = r.get("Target", "")
                    if "notesSlide" in tgt:
                        nn = "ppt/notesSlides/" + tgt.rsplit("/", 1)[-1]
                        if nn in z.namelist():
                            texts = ["".join(x.text or "" for x in p.iter(f"{{{NS['a']}}}t")).strip()
                                     for p in _read(z, nn).iter(f"{{{NS['a']}}}p")]
                            texts = [t for t in texts if t and not t.isdigit()]
                            notes = "\n".join(texts)
            if not paras and not notes:
                continue
            title, *body = paras or [""]
            block = f"## Slide {i}: {title}".rstrip(": ") + "\n\n" + "\n".join(f"- {b}" for b in body)
            if notes:
                block += f"\n\n_Speaker notes:_ {notes}"
            out.append(block.strip())
    if not out:
        raise Skip("no text found")
    return Converted("\n\n".join(out) + "\n", "full")


def _col_index(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def conv_xlsx(data: bytes, _p: Path) -> Converted:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in _read(z, "xl/sharedStrings.xml").iterfind("s:si", NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['s']}}}t")))
        wb = _read(z, "xl/workbook.xml")
        rels = {r.get("Id"): r.get("Target") for r in _read(z, "xl/_rels/workbook.xml.rels")}
        out, cut_any = [], False
        for sh in wb.iterfind("s:sheets/s:sheet", NS):
            target = rels.get(sh.get(f"{{{NS['r']}}}id"), "")
            path = target.lstrip("/") if target.startswith("/") else "xl/" + target
            if path not in z.namelist():
                continue
            rows: list[list[str]] = []
            total = 0
            for row in _iter_rows(z.open(path)):
                total += 1
                if len(rows) <= MAX_TABLE_ROWS:
                    r: list[str] = []
                    for ref, typ, val in row:
                        i = _col_index(ref)
                        r += [""] * (i + 1 - len(r))
                        r[i] = shared[int(val)] if typ == "s" and val.isdigit() and int(val) < len(shared) else val
                    rows.append(r)
            md, cut = _sheet_md(sh.get("name", "Sheet"), rows, total)
            cut_any |= cut
            out.append(md)
    if not out:
        raise Skip("no sheets found")
    return Converted("\n".join(out), "table-summary" if cut_any else "full",
                     "rows capped; sheets with personal-data columns have no values" if cut_any else "")


def _iter_rows(fh):
    """Stream rows of a worksheet as lists of (cell ref, type, raw value)."""
    S = f"{{{NS['s']}}}"
    for _ev, el in ET.iterparse(fh, events=("end",)):
        if el.tag != S + "row":
            continue
        cells = []
        for c in el.iterfind("s:c", NS):
            typ = c.get("t", "")
            if typ == "inlineStr":
                val = "".join(t.text or "" for t in c.iter(S + "t"))
            else:
                v = c.find("s:v", NS)
                val = v.text if v is not None and v.text else ""
            if val != "":
                cells.append((c.get("r", "A1"), typ, val))
        el.clear()
        if cells:
            yield cells


def conv_pdf(data: bytes, _p: Path) -> Converted:
    try:
        from pypdf import PdfReader
    except ImportError:
        raise Unreadable("PDF text needs the optional 'pypdf' package")
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [(pg.extract_text() or "").strip() for pg in reader.pages]
    except Exception as e:  # noqa: BLE001  (pypdf raises many types on damaged files)
        raise Unreadable(f"unreadable PDF ({type(e).__name__})")
    chars = sum(len(t) for t in pages)
    if chars < 40 * max(len(pages), 1):
        raise Skip("no text layer (scanned PDF); OCR is out of scope")
    body = "\n\n".join(f"## Page {i}\n\n{t}" for i, t in enumerate(pages, 1) if t)
    return Converted(body + "\n", "full")


class _HTMLText(HTMLParser):
    BLOCK = {"p", "div", "section", "article", "header", "footer", "main", "aside", "blockquote", "figure", "figcaption",
             "ul", "ol", "table", "br", "hr", "pre", "nav", "form", "dl", "dt", "dd"}
    DROP = {"script", "style", "noscript", "template", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.drop = 0
        self.scripts = 0
        self.row: list[str] | None = None
        self.cell: list[str] | None = None
        self.rows: list[list[str]] = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.scripts += 1
        if tag in self.DROP:
            self.drop += 1
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
        elif self.cell is None:
            if re.fullmatch(r"h[1-6]", tag):
                self.out.append("\n\n" + "#" * min(int(tag[1]) + 1, 6) + " ")
            elif tag == "li":
                self.out.append("\n- ")
            elif tag in self.BLOCK:
                self.out.append("\n\n")

    def handle_endtag(self, tag):
        if tag in self.DROP:
            self.drop = max(0, self.drop - 1)
        elif tag in ("td", "th") and self.cell is not None:
            self.row.append(" ".join(self.cell))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if any(self.row):
                self.rows.append(self.row)
            self.row = None
        elif tag == "table" and self.rows:
            self.out.append("\n\n" + _table(self.rows[: MAX_TABLE_ROWS + 1]) + "\n")
            self.rows = []
        elif re.fullmatch(r"h[1-6]", tag) or tag in self.BLOCK:
            self.out.append("\n\n")

    def handle_data(self, data):
        if self.drop:
            return
        t = re.sub(r"\s+", " ", data)
        if self.cell is not None:
            if t.strip():
                self.cell.append(t.strip())
        else:
            self.out.append(t)


def conv_html(data: bytes, _p: Path) -> Converted:
    h = _HTMLText()
    h.feed(data.decode("utf-8", errors="replace"))
    h.close()
    body = re.sub(r"[ \t]*\n[ \t]*", "\n", "".join(h.out))
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    if len(re.sub(r"[\W_]+", "", body)) < 40 and h.scripts:
        raise NeedsJavascript()
    if not body:
        raise Skip("no text found")
    return Converted(body + "\n", "full")


CONVERTERS = {
    ".html": conv_html, ".htm": conv_html,
    ".md": conv_text, ".markdown": conv_text, ".txt": conv_text,
    ".csv": conv_csv, ".tsv": conv_csv,
    ".docx": conv_docx, ".pptx": conv_pptx, ".xlsx": conv_xlsx, ".pdf": conv_pdf,
}


# Names that software writes into the author field when nobody typed one: not people.
TOOL_AUTHORS = {"openpyxl", "python-docx", "python-pptx", "steve canny", "microsoft office user", "microsoft office",
                "microsoft corporation", "admin", "administrator", "user", "owner", "unknown", "anonymous", "author",
                "reportlab", "libreoffice", "google", "pdfium", "wps office", "apache poi", "hp", "pc"}


def _person(name: str) -> bool:
    n = name.strip().lower()
    return bool(n) and n not in TOOL_AUTHORS and not n.startswith(("anonymous", "microsoft", "adobe", "libreoffice"))


def doc_authors(ext: str, data: bytes) -> dict:
    """Author and last editor recorded inside the file itself. Empty if the file does not say."""
    out: dict = {}
    try:
        if ext in (".docx", ".pptx", ".xlsx"):
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if "docProps/core.xml" in z.namelist():
                    root = _read(z, "docProps/core.xml")
                    for tag, key in (("{http://purl.org/dc/elements/1.1/}creator", "author"),
                                     ("{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}"
                                      "lastModifiedBy", "last_modified_by")):
                        el = root.find(tag)
                        if el is not None and (el.text or "").strip():
                            out[key] = el.text.strip()
        elif ext == ".pdf":
            from pypdf import PdfReader
            meta = PdfReader(io.BytesIO(data)).metadata
            if meta and (meta.author or "").strip():
                out["author"] = meta.author.strip()
    except Exception:  # noqa: BLE001  (metadata is best effort)
        pass
    return {k: v for k, v in out.items() if _person(v)}


# ---------------------------------------------------------------- books and documents that need a decision

def _valid_isbn(s: str) -> bool:
    if len(s) == 13 and s.isdigit() and s.startswith(("978", "979")):
        return sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(s)) % 10 == 0
    if len(s) == 10 and s[:9].isdigit() and (s[9].isdigit() or s[9] == "X"):
        return sum((10 if c == "X" else int(c)) * (10 - i) for i, c in enumerate(s)) % 11 == 0
    return False


def find_isbn(text: str) -> str | None:
    """First checksum-valid number printed after the word ISBN, preferring ISBN-13."""
    found = []
    for m in re.finditer(r"ISBN(?:[-\s]?1[03])?[^0-9]{0,30}([0-9][0-9\-\u2010-\u2013 ]{8,20}[0-9Xx])", text, re.I):
        raw = re.sub(r"[^0-9X]", "", m.group(1).upper())
        for cand in (raw[:13], raw[:10]):
            if _valid_isbn(cand):
                found.append(cand)
                break
    return next((x for x in found if len(x) == 13), found[0] if found else None)


def pdf_info(data: bytes) -> dict:
    """Cheap look at a PDF without extracting all of it: page count, ISBN, table of contents."""
    try:
        from pypdf import PdfReader
    except ImportError:
        raise Unreadable("PDF text needs the optional 'pypdf' package")
    try:
        reader = PdfReader(io.BytesIO(data))
        n = len(reader.pages)
    except Exception as e:  # noqa: BLE001
        raise Unreadable(f"unreadable PDF ({type(e).__name__})")
    info: dict = {"pages": n, "isbn": None, "toc": []}
    if n < BOOK_MIN_PAGES:
        return info
    texts = []
    try:
        texts.append(" ".join(f"{k} {v}" for k, v in (reader.metadata or {}).items()))
    except Exception:  # noqa: BLE001
        pass
    for i in [*range(min(15, n)), *range(max(15, n - 3), n)]:
        try:
            texts.append(reader.pages[i].extract_text() or "")
        except Exception:  # noqa: BLE001
            continue
    info["isbn"] = find_isbn("\n".join(texts))
    for t in texts[1:6]:  # the first pages that carry real text: a title page, or the start of chapter one
        t = re.sub(r"\s+", " ", t).strip()
        if len(t) >= 80:
            info["opening"] = t[:400]
            break

    def walk(items, depth):
        for it in items:
            if len(info["toc"]) >= 80:
                return
            if isinstance(it, list):
                if depth < 1:
                    walk(it, depth + 1)
            elif getattr(it, "title", None):
                info["toc"].append("  " * depth + "- " + re.sub(r"\s+", " ", str(it.title)).strip())
    try:
        walk(reader.outline, 0)
    except Exception:  # noqa: BLE001  (broken outlines are common; the card works without one)
        pass
    return info


# Signals that a document may be about a private person. They do not decide anything: a hit only holds the file
# until an agent (or a human the agent asks) has looked at what kind of document it is.
_DOC_KINDS = [
    ("payslip", r"lohnabrechnung|gehaltsabrechnung|entgeltabrechnung|payslip|pay slip|bordro"),
    ("bank statement", r"kontoauszug|bank statement|hesap ekstresi"),
    ("tax document", r"lohnsteuerbescheinigung|steuerbescheid|einkommensteuererkl"),
    ("CV", r"lebenslauf|curriculum vitae|ozgecmis|resume of"),
    ("employment contract", r"arbeitsvertrag|employment (contract|agreement)|is sozlesmesi"),
    ("medical document", r"arztbrief|patientenakte|medical record|discharge summary|epikriz"),
    ("identity document", r"personalausweis|reisepass|nufus cuzdani"),
]


def personal_signals(name: str, text: str) -> list[str]:
    out = []
    head = fold(name.replace("_", " ") + "\n" + text[:600])
    for label, rx in _DOC_KINDS:
        if re.search(rx, head):
            out.append(f"looks like a {label}")
    if re.search(r"(geburtsdatum|date of birth|dogum tarihi)\W{0,15}\d{1,4}[./\-]\d{1,2}[./\-]\d{2,4}", fold(text)):
        out.append("contains a date of birth")
    for m in re.finditer(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b", text):
        raw = m.group(0).replace(" ", "")
        if 15 <= len(raw) <= 34 and int("".join(str(int(c, 36)) for c in raw[4:] + raw[:4])) % 97 == 1:
            out.append("contains a bank account number (IBAN)")
            break
    if len({e.lower() for e in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text)}) >= 20:
        out.append("contains 20 or more email addresses")
    return out


ACTIONS = ("full", "card", "skip", "note")


# ---------------------------------------------------------------- state: manifests, decisions, cache

def _key(prefix: str) -> str:
    return hashlib.sha256(prefix.encode()).hexdigest()[:12]


def _manifest_path(dest: Path, prefix: str) -> Path:
    # one manifest per prefix, so ingesting a second source never touches the first one's notes
    return dest / ".ingest" / f"manifest-{_key(prefix)}.json"


def _decisions_path(dest: Path, prefix: str) -> Path:
    return dest / ".ingest" / f"decisions-{_key(prefix)}.json"


def _load(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _save(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def decide(dest: Path, prefix: str, source_path: str, *, action: str | None = None, summary: str | None = None,
           summary_source: str | None = None, by: str | None = None, isbn: str | None = None,
           clear: bool = False) -> dict:
    """Record a decision about one file. It is tied to the file's content, so a changed file is asked about again
    and a moved file is not. Takes effect on the next ingest run."""
    dest = dest.resolve()
    man = _load(_manifest_path(dest, prefix), None)
    if man is None or source_path not in man["files"]:
        raise SystemExit(f"{source_path!r} is not a known file under prefix {prefix!r}; run ingest first")
    if action is not None and action not in ACTIONS:
        raise SystemExit(f"action must be one of {', '.join(ACTIONS)}")
    if summary and find_secrets(summary):
        raise SystemExit("the summary looks like it contains a secret")
    if summary and not summary_source:
        raise SystemExit("a summary needs --summary-source (a URL, or the file it was written from)")
    if isbn:
        isbn = re.sub(r"[^0-9Xx]", "", isbn).upper()
        if not _valid_isbn(isbn):
            raise SystemExit("that is not a valid ISBN (checksum fails)")
    digest = man["files"][source_path]["hash"]
    path = _decisions_path(dest, prefix)
    all_ = _load(path, {})
    if clear:  # an agent got it wrong: forget the decision, the file is asked about again
        all_.pop(digest, None)
        _save(path, all_)
        return {}
    d = all_.get(digest, {})
    for k, v in (("action", action), ("summary", summary), ("summary_source", summary_source), ("by", by),
                 ("isbn", isbn)):
        if v:
            d[k] = v
    if d.get("action") == "note" and not d.get("summary"):
        raise SystemExit("action 'note' needs --summary: it becomes the text of the note")
    all_[digest] = d
    _save(path, all_)
    return d


def review_queue(dest: Path, prefix: str) -> dict:
    man = _load(_manifest_path(dest.resolve(), prefix), {"files": {}})
    held = [{"source": k, "reasons": e.get("reasons", [])} for k, e in sorted(man["files"].items())
            if e["status"] == "held"]
    books = [{"source": k, "isbn": e["isbn"], "opening": e.get("opening")} for k, e in sorted(man["files"].items())
             if e["status"] == "ok" and e.get("isbn") and not e.get("has_summary")]
    return {"needs_decision": held, "books_without_summary": books}


class _Cache:
    """Converted text by content hash, so a moved or renamed file is not converted again. Not for git."""

    def __init__(self, dest: Path, enabled: bool):
        self.dir, self.enabled = dest / ".ingest" / "cache", enabled

    def get(self, digest: str) -> dict | None:
        f = self.dir / f"{digest}.json.gz"
        if not f.exists():
            return None
        d = json.loads(gzip.decompress(f.read_bytes()))
        return d if d.get("v") == CONVERTER_VERSION else None

    def put(self, digest: str, doc: dict) -> None:
        if not self.enabled:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        ignore = self.dir / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n")
        (self.dir / f"{digest}.json.gz").write_bytes(gzip.compress(json.dumps({**doc, "v": CONVERTER_VERSION}).encode()))

    def prune(self) -> None:
        if not self.enabled or not self.dir.exists():
            return
        live = set()
        for m in self.dir.parent.glob("manifest-*.json"):
            live |= {e["hash"] for e in _load(m, {"files": {}})["files"].values() if e["status"] == "ok"}
        for f in self.dir.glob("*.json.gz"):
            if f.name.removesuffix(".json.gz") not in live:
                f.unlink()


# ---------------------------------------------------------------- ingest

@dataclass
class Report:
    written: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)      # {source, reason}
    failed: list[dict] = field(default_factory=list)       # {source, reason}: could not read; old note kept
    held: list[dict] = field(default_factory=list)         # {source, reasons}: waiting for a decision
    partial: list[dict] = field(default_factory=list)      # {source, conversion, note}
    unresolved: list[dict] = field(default_factory=list)   # references to files that do not exist
    duplicates: list[list[str]] = field(default_factory=list)
    skipped_folders: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)      # left out because the owner asked for it
    converted: int = 0
    links: int = 0

    def as_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k not in ("links", "converted")}
        d["counts"] = {"written": len(self.written), "unchanged": len(self.unchanged), "removed": len(self.removed),
                       "converted": self.converted, "held": len(self.held), "skipped": len(self.skipped),
                       "failed": len(self.failed), "partial": len(self.partial), "inferred_links": self.links,
                       "excluded": len(self.excluded)}
        return d


def _sha_file(p: Path) -> str:
    with open(p, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _iso(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe(seg: str) -> str:
    return re.sub(r'[\\:*?"<>|]', "-", seg).strip() or "_"


def group_of(rel: Path, depth: int | None, fixed: str | None) -> str | None:
    """The business/group a file belongs to: a fixed name, or the folder at `depth` (1 = first folder)."""
    if fixed:
        return fixed
    if depth and len(rel.parts) > depth:
        return _safe(rel.parts[depth - 1]).lower().replace(" ", "-")
    return None


def _name_key(name: str) -> str:
    """Comparable form of a file name or title: no extension, case/accents folded, separators unified."""
    name = re.sub(r"(\.(md|markdown|txt|docx|pptx|xlsx|pdf|csv|tsv|html|htm))+$", "", name, flags=re.I)
    return re.sub(r"[\s_\-]+", " ", fold(name)).strip()


def _split(body: str, size: int) -> list[str]:
    """Cut at paragraph breaks, falling back to line breaks and then to a hard cut."""
    parts, rest = [], body
    while len(rest) > size:
        cut = rest.rfind("\n\n", size // 2, size)
        if cut < 0:
            cut = rest.rfind("\n", size // 2, size)
        if cut < 0:
            cut = size
        parts.append(rest[:cut].strip() + "\n")
        rest = rest[cut:].lstrip("\n")
    if rest.strip():
        parts.append(rest.strip() + "\n")
    return parts


def _fm(d: dict) -> str:
    return "---\n" + yaml.safe_dump(d, allow_unicode=True, sort_keys=False, width=1000).strip() + "\n---\n\n"


def _out_path(base: Path, rel: Path) -> str:
    # a note is named like its source plus .md: the original extension stays visible and a.docx / a.pdf don't collide
    name = _safe(rel.name) if rel.suffix.lower() == ".md" else _safe(rel.name) + ".md"
    return (base / Path(*[_safe(s) for s in rel.parts[:-1]]) / name).as_posix()


def _examine(p: Path, size: int, decision: dict) -> dict:
    """Turn one file into {status: ok|held|skipped, ...}. Raises Unreadable if it cannot be read right now."""
    ext = p.suffix.lower()
    action = decision.get("action")
    if action == "skip":
        return {"status": "skipped", "reason": "excluded by decision"}
    limit = MAX_PDF_BYTES if ext == ".pdf" else MAX_BYTES
    if size > limit:
        why = f"larger than {limit // 1_000_000} MB"
        return {"status": "ok", "doc": {"body": f"Not converted: {why}. Open the source for content.\n",
                                        "conversion": "stub", "note": why}}
    try:
        data = p.read_bytes()
    except OSError as e:
        raise Unreadable(f"cannot read file ({type(e).__name__})")

    if action == "note":
        return {"status": "ok", "doc": {"body": decision["summary"].strip() + "\n", "conversion": "description"}}

    info = pdf_info(data) if ext == ".pdf" else {}
    isbn = info.get("isbn") or decision.get("isbn")
    is_book = bool(isbn) or action == "card"
    if is_book and action != "full":
        toc = info.get("toc") or []
        body = "Book. Only this card is stored; open the source file for the text.\n"
        if info.get("opening"):
            body += f"\n## Opening text of the file\n\n> {info['opening']}\n\nCheck that this is the book the file name says before trusting a summary.\n"
        if toc:
            body += "\n## Contents\n\n" + "\n".join(toc) + "\n"
        extra = {"type": "book", "opening": info.get("opening")}
        if isbn:
            extra["isbn"] = isbn
        if info.get("pages"):
            extra["pages"] = info["pages"]
        found = find_secrets(body)
        if found:
            return {"status": "skipped", "reason": f"looks like it contains a secret ({', '.join(found)})"}
        return {"status": "ok", "doc": {"body": body, "conversion": "card", "extra": extra,
                                        "authors": doc_authors(ext, data)}}

    try:
        conv = CONVERTERS[ext](data, p)
    except NeedsJavascript:
        return {"status": "held", "reasons": ["HTML page that only renders with JavaScript"]}
    except (Skip, Unreadable) as e:
        if isinstance(e, Unreadable):
            raise
        return {"status": "skipped", "reason": str(e)}
    except Exception as e:  # noqa: BLE001  (damaged or half-synced file)
        raise Unreadable(f"conversion failed ({type(e).__name__})")

    found = find_secrets(conv.body)
    if found:  # same rule as write_note, and no decision overrides it; the reason names the kind, never the value
        return {"status": "skipped", "reason": f"looks like it contains a secret ({', '.join(found)})"}
    if action != "full":
        reasons = []
        if info.get("pages", 0) >= LONG_PDF_PAGES:
            reasons.append(f"long PDF without an ISBN ({info['pages']} pages): book card or full text?")
        reasons += personal_signals(p.name, conv.body)
        if reasons:
            return {"status": "held", "reasons": reasons}
    return {"status": "ok", "doc": {"body": conv.body, "conversion": conv.conversion, "note": conv.note,
                                    "authors": doc_authors(ext, data)}}


def _render(out_key: str, key: str, entry: dict, doc: dict, decision: dict, st: os.stat_result, opts: dict,
            titles: dict[str, str], rep: Report) -> dict[str, str]:
    rel = Path(key)
    title = rel.stem
    body = doc["body"]
    linked: list[str] = []
    text = fold(body)
    for out, t in titles.items():
        # one-word or short names (IMPACT, README, findings) occur in ordinary prose and would link everything
        if out == out_key or len(t) < MIN_TITLE_LEN or len(_name_key(t).split()) < 2:
            continue
        ft = fold(t)
        if ft in text and re.search(r"(?<![\w])" + re.escape(ft) + r"(?![\w])", text):
            linked.append(Path(out).name.removesuffix(".md"))
    refs = set(re.findall(r"[\w.\-]+\.md\b", body))
    if refs:
        by_name = {_name_key(t): out for out, t in titles.items()}
        for ref in sorted(refs):
            target = by_name.get(_name_key(ref))
            if target is None:
                rep.unresolved.append({"in": key, "reference": ref})
            elif target != out_key:
                linked.append(Path(target).name.removesuffix(".md"))
    linked = sorted(set(linked))
    rep.links += len(linked)

    fm: dict = {"title": title}
    g = group_of(rel, opts["group_depth"], opts["group"])
    if g:
        fm["business"] = g
    fm.update({k: v for k, v in (doc.get("extra") or {}).items() if k != "opening"})
    fm.update({"visibility": opts["visibility"], "derived": True, "source_path": key})
    if opts["label"]:
        fm["source_label"] = opts["label"]
    fm.update({"source_type": rel.suffix.lower().lstrip("."), "source_modified": _iso(st.st_mtime),
               "source_size": st.st_size, "content_hash": entry["hash"], "conversion": doc["conversion"]})
    fm.update(doc.get("authors") or {})
    if doc.get("note"):
        fm["conversion_note"] = doc["note"]
    if decision.get("by"):
        fm["reviewed_by"] = decision["by"]
    if decision.get("summary") and doc["conversion"] != "description":
        fm["summary_source"] = decision.get("summary_source")
        body = f"## Summary\n\n{decision['summary'].strip()}\n\n{body}"

    related = ""
    if linked:
        related = "\n## Related (inferred from mentions; not confirmed)\n\n" + \
                  "\n".join(f"- [[{x}]]" for x in linked) + "\n"
    parts = _split(body, PART_CHARS) if len(body) > PART_CHARS else []
    if len(parts) < 2:
        if not re.match(r"\s*#\s+\S", body):
            body = f"# {title}\n\n{body}"
        return {out_key: _fm(fm) + body + related}

    stem = Path(out_key).name.removesuffix(".md")
    total, width = len(parts), len(str(len(parts)))
    names = [f"{stem} part {i:0{width}d}" for i in range(1, total + 1)]
    head = f"# {title}\n\nLong document, split into {total} parts.\n\n" + "\n".join(f"- [[{x}]]" for x in names) + "\n"
    files = {out_key: _fm({**fm, "parts": total}) + head + related}
    folder = Path(out_key).parent / f"{stem} parts"
    for i, (name, chunk) in enumerate(zip(names, parts), 1):
        pt = f"{title} (part {i} of {total})"
        files[(folder / f"{name}.md").as_posix()] = \
            _fm({**fm, "title": pt, "part": i, "parts": total, "part_of": out_key}) + \
            f"# {pt}\n\nPart of [[{stem}]].\n\n{chunk}"
    return files


def ingest(source: Path, dest: Path, *, prefix: str = "", group_depth: int | None = None,
           group: str | None = None, visibility: str = "internal", dry_run: bool = False,
           source_label: str = "", source_id: str = "", exclude: tuple[str, ...] = ()) -> Report:
    """Mirror `source` into `dest/<prefix>/…`.

    Incremental: a file whose size and date are unchanged is not opened; one whose content is unchanged is not
    converted. A note is removed only when its source file is gone or is now excluded, never because a read failed.
    """
    source, dest = source.resolve(), dest.resolve()
    if not source.is_dir():
        raise SystemExit(f"source is not a directory: {source}")
    rep = Report()
    owner = source_id or str(source)
    mpath = _manifest_path(dest, prefix)
    man = _load(mpath, {"source": owner, "files": {}})
    if man["source"] != owner:
        raise SystemExit(f"prefix {prefix!r} belongs to another source ({man['source']}). Use a different --prefix, "
                         "or pass the same --source-id if this is the same drive at a new path.")
    old: dict[str, dict] = man["files"]
    decisions = _load(_decisions_path(dest, prefix), {})
    cache = _Cache(dest, enabled=not dry_run)
    base = Path(prefix) if prefix else Path()
    opts = {"group_depth": group_depth, "group": group, "visibility": visibility, "label": source_label}
    opts_fp = _sha(json.dumps(opts, sort_keys=True).encode())[:12]

    # Exclusions are remembered: a re-run without --exclude keeps them, so a left-out folder never creeps back in.
    exclude = tuple(exclude) or tuple(man.get("exclude", ()))
    man["exclude"] = list(exclude)
    files = _walk(source, rep, exclude)
    if not files and old:
        raise SystemExit(f"source has no files but {len(old)} were ingested before; "
                         "refusing to delete their notes (is the drive mounted?)")

    new: dict[str, dict] = {}
    pending: list[tuple[str, dict, dict, dict, os.stat_result]] = []   # to render: key, entry, doc, decision, stat
    seen_hash: dict[str, str] = {}
    for p in files:
        rel = p.relative_to(source)
        key = rel.as_posix()
        ext = p.suffix.lower()
        if ext not in CONVERTERS:
            rep.skipped.append({"source": key, "reason": f"unsupported type {ext or '(none)'}"})
            continue
        prev = old.get(key)
        try:
            st = p.stat()
            same_stat = bool(prev) and prev["size"] == st.st_size and prev["mtime_ns"] == st.st_mtime_ns
            digest = prev["hash"] if same_stat and prev["status"] != "failed" else _sha_file(p)
        except OSError as e:
            reason = f"cannot read file ({type(e).__name__})"
            rep.failed.append({"source": key, "reason": reason})
            if prev:
                new[key] = {**prev, "status": "failed", "reason": reason}
            continue
        if digest in seen_hash:
            rep.duplicates.append([seen_hash[digest], key])
        seen_hash[digest] = key
        decision = decisions.get(digest, {})
        dec_fp = _sha(json.dumps(decision, sort_keys=True).encode())[:12]
        out_key = _out_path(base, rel)
        entry = {"hash": digest, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "v": CONVERTER_VERSION,
                 "opts": opts_fp, "dec": dec_fp}
        untouched = (prev and prev["status"] != "failed" and prev["hash"] == digest
                     and prev["v"] == CONVERTER_VERSION and prev["opts"] == opts_fp and prev["dec"] == dec_fp
                     and all((dest / o).exists() for o in prev.get("outs", [])))
        if untouched:
            new[key] = {**prev, **entry}
            rep.unchanged += prev.get("outs", [])
            if prev["status"] == "skipped":
                rep.skipped.append({"source": key, "reason": prev["reason"]})
            elif prev["status"] == "held":
                rep.held.append({"source": key, "reasons": prev["reasons"]})
            continue
        doc = cache.get(digest) if not decision else None
        if doc is None:
            try:
                res = _examine(p, st.st_size, decision)
            except Unreadable as e:
                rep.failed.append({"source": key, "reason": str(e)})
                new[key] = {**entry, "status": "failed", "reason": str(e), "outs": (prev or {}).get("outs", [])}
                continue
            rep.converted += 1
            if res["status"] == "skipped":
                rep.skipped.append({"source": key, "reason": res["reason"]})
                new[key] = {**entry, "status": "skipped", "reason": res["reason"], "outs": []}
                continue
            if res["status"] == "held":
                rep.held.append({"source": key, "reasons": res["reasons"]})
                new[key] = {**entry, "status": "held", "reasons": res["reasons"], "outs": []}
                continue
            doc = res["doc"]
            if not decision:
                cache.put(digest, doc)
        entry.update(status="ok", outs=[out_key], isbn=(doc.get("extra") or {}).get("isbn"),
                     opening=(doc.get("extra") or {}).get("opening"),
                     has_summary=bool(decision.get("summary")))
        new[key] = entry
        if doc["conversion"] not in ("full", "card", "description"):
            rep.partial.append({"source": key, "conversion": doc["conversion"], "note": doc.get("note", "")})
        pending.append((key, entry, doc, decision, st))

    titles = {_out_path(base, Path(k)): Path(k).stem for k, e in new.items() if e["status"] == "ok"}
    for key, entry, doc, decision, st in pending:
        rendered = _render(_out_path(base, Path(key)), key, entry, doc, decision, st, opts, titles, rep)
        entry["outs"] = list(rendered)
        for path, text in rendered.items():
            f = dest / path
            if f.exists() and f.read_text(encoding="utf-8") == text:
                rep.unchanged.append(path)
                continue
            if not dry_run:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text, encoding="utf-8")
            rep.written.append(path)

    produced = {o for e in new.values() for o in e.get("outs", [])}
    before = {o for e in old.values() for o in e.get("outs", [])}
    rep.removed = sorted(before - produced)
    if not dry_run:
        for path in rep.removed:
            f = dest / path
            if f.is_file():
                f.unlink()
        _save(mpath, {"source": owner, "files": new, "exclude": list(exclude)})
        cache.prune()
    return rep

"""Evidence for drafting an ontology. Deterministic and read-only: it counts, it does not decide what anything means.

An agent reads this report, drafts an ontology (what the folders mean, which kinds of things exist, how they relate),
and a human confirms it once. See docs/ingest-agent.md.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path

from .notes import fold, split_frontmatter

TOP = 25
ORG_SUFFIX = re.compile(r"\b(GmbH|AG|SE|KG|UG|OHG|e\.V\.|Inc\.?|Ltd\.?|LLC|Corp\.?|Co\.|BV|SAS|S\.A\.|A\.Ş\.|Ltd\. Şti\.)$")
CAP = r"[A-ZÄÖÜ][\wäöüßÄÖÜ'\-]+"
PHRASE = re.compile(rf"\b({CAP}(?:\s+(?:{CAP}|&|of|von|van|de|der|und|and)){{0,3}})\b")
VERSION_NOISE = re.compile(r"(\(\d+\)|[ _\-]copy\b|[ _\-]kopie\b|[ _\-]final\b|[ _\-]v\d+\b|[ _\-]\d{1,2}$|[ _\-]\d{4}[\-_.]\d{2}[\-_.]\d{2})", re.I)


def _read_notes(store: Path, prefix: str):
    root = store / prefix if prefix else store
    for f in sorted(root.rglob("*.md")):
        rel = f.relative_to(store)
        if any(p.startswith(".") for p in rel.parts):
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        fm, body, _ok = split_frontmatter(text)
        yield rel.as_posix(), fm, body


def _file_family(name: str) -> str:
    """The shape of a file name: digits become #, so Art_Smith-2020 and Art_Jones-2021 look alike."""
    stem = re.sub(r"\.(pdf|docx|pptx|xlsx|csv|md|txt|html)(\.md)?$", "", name, flags=re.I)
    head = re.split(r"[_\- ]", stem, maxsplit=1)[0]
    return re.sub(r"\d", "#", head)[:20]


def infer(store: Path, prefix: str = "") -> dict:
    store = store.resolve()
    docs: dict[str, dict] = {}       # one entry per source document (parts are folded into their parent)
    for rel, fm, body in _read_notes(store, prefix):
        key = fm.get("part_of") or rel
        d = docs.setdefault(key, {"rel": key, "fm": {}, "text": []})
        if "part_of" not in fm:
            d["fm"] = fm
        d["text"].append(body)
    for d in docs.values():
        d["body"] = "\n".join(d.pop("text"))
    n = len(docs)
    if not n:
        return {"documents": 0}

    # --- folders: what lives where
    folders: dict[str, dict] = {}
    for d in docs.values():
        parts = Path(d["rel"]).parts[:-1]
        for depth in range(1, min(len(parts), 3) + 1):
            f = folders.setdefault("/".join(parts[:depth]), {"documents": 0, "types": Counter(), "families": Counter(),
                                                             "modified": []})
            f["documents"] += 1
            f["types"][d["fm"].get("source_type", "md")] += 1
            f["families"][_file_family(Path(d["rel"]).name)] += 1
            if d["fm"].get("source_modified"):
                f["modified"].append(str(d["fm"]["source_modified"])[:10])
    folder_out = [{"path": k, "documents": v["documents"], "source_types": dict(v["types"].most_common(4)),
                   "name_families": dict(v["families"].most_common(4)),
                   "modified": [min(v["modified"]), max(v["modified"])] if v["modified"] else None}
                  for k, v in sorted(folders.items(), key=lambda kv: (kv[0].count("/"), -kv[1]["documents"]))
                  if k.count("/") <= 2][:60]

    # --- frontmatter keys, apart from the ones the ingest writes itself
    own = {"title", "business", "visibility", "derived", "source_path", "source_label", "source_type", "source_modified",
           "source_size", "content_hash", "conversion", "conversion_note", "part", "parts", "part_of", "pages"}
    keys: dict[str, Counter] = defaultdict(Counter)
    for d in docs.values():
        for k, v in d["fm"].items():
            if k not in own:
                keys[k][str(v)[:60]] += 1
    key_out = {k: {"documents": sum(c.values()), "distinct_values": len(c), "common": dict(c.most_common(5))}
               for k, c in sorted(keys.items(), key=lambda kv: -sum(kv[1].values()))[:TOP]}

    # --- recurring names: capitalised phrases found in several documents
    lower_seen: Counter = Counter()
    cap_seen: Counter = Counter()
    for d in docs.values():
        for w in re.findall(r"\b[\wäöüßÄÖÜ]{3,}\b", d["body"]):
            (cap_seen if w[0].isupper() else lower_seen)[w.lower()] += 1
    df: Counter = Counter()
    where: dict[str, set] = defaultdict(set)
    for d in docs.values():
        seen = set()
        text = re.sub(r"^#+ .*$", " ", d["body"], flags=re.M)
        for m in PHRASE.finditer(text):
            ph = m.group(1).strip()
            first = ph.split()[0]
            before = text[max(0, m.start() - 3):m.start()].rstrip(" \t*_>")
            # a single word at the start of a line or sentence is just a word (German nouns are always capitalised)
            if " " not in ph and (not before or before[-1] in ".:!?\n|#-•\u2022"):
                continue
            common = lower_seen[first.lower()] > 0.3 * (lower_seen[first.lower()] + cap_seen[first.lower()])
            if common or len(ph) < 4:
                continue
            seen.add(ph)
        for ph in seen:
            df[ph] += 1
            where[ph].add(Path(d["rel"]).parts[1] if len(Path(d["rel"]).parts) > 2 else "")
    names = []
    for ph, c in df.most_common(400):
        if c < max(3, n // 40):
            break
        words = ph.split()
        kind = ("organization-like (legal suffix)" if ORG_SUFFIX.search(ph) else
                "organization or product (single capitalised word)" if len(words) == 1 else
                "person-like (two capitalised words)" if len(words) == 2 else "name or title")
        names.append({"name": ph, "documents": c, "hint": kind, "areas": sorted(a for a in where[ph] if a)[:4]})
        if len(names) >= 40:
            break

    # --- recurring headings: the shape documents share
    heads: Counter = Counter()
    for d in docs.values():
        heads.update({re.sub(r"\s+", " ", fold(h)).strip(" :") for h in re.findall(r"^#{2,3} (.{3,60})$", d["body"], re.M)
                      if not re.match(r"(page|part|slide)\b", fold(h)) and not fold(h).startswith("related (inferred")})
    head_out = [{"heading": h, "documents": c} for h, c in heads.most_common(20) if c >= max(3, n // 40)]

    # --- authors recorded in the files
    authors = Counter(str(d["fm"][k]) for d in docs.values() for k in ("author", "last_modified_by") if d["fm"].get(k))

    # --- links between documents (inferred mentions and wikilinks), as clusters
    stem = {Path(d["rel"]).name.removesuffix(".md"): d["rel"] for d in docs.values()}
    adj: dict[str, set] = defaultdict(set)
    for d in docs.values():
        for t in re.findall(r"\[\[([^\]|#]+)", d["body"]):
            tgt = stem.get(t.strip())
            if tgt and tgt != d["rel"]:
                adj[d["rel"]].add(tgt)
                adj[tgt].add(d["rel"])
    seen_c, clusters = set(), []
    for start in adj:
        if start in seen_c:
            continue
        comp, todo = set(), [start]
        while todo:
            x = todo.pop()
            if x not in comp:
                comp.add(x)
                todo += adj[x] - comp
        seen_c |= comp
        clusters.append(sorted(comp))
    clusters.sort(key=len, reverse=True)

    # --- duplicates and versions: the same name once the noise is stripped, or the same content
    by_name: dict[tuple, list] = defaultdict(list)
    by_hash: dict[str, list] = defaultdict(list)
    for d in docs.values():
        folder = str(Path(d["rel"]).parent)
        name = re.sub(r"\s+", " ", VERSION_NOISE.sub("", Path(d["rel"]).name.removesuffix(".md"))).strip().lower()
        by_name[(folder, name)].append(d["rel"])
        if d["fm"].get("content_hash"):
            by_hash[d["fm"]["content_hash"]].append(d["rel"])
    seen_d, dupe_out = set(), []
    for v in list(by_name.values()) + list(by_hash.values()):
        k = tuple(sorted(v))
        if len(k) > 1 and k not in seen_d:
            seen_d.add(k)
            dupe_out.append(list(k))

    return {
        "documents": n,
        "folders": folder_out,
        "frontmatter_keys": key_out,
        "recurring_names": names,
        "recurring_headings": head_out,
        "authors": dict(authors.most_common(15)),
        "link_clusters": [{"size": len(c), "members": c[:8]} for c in clusters[:8]],
        "duplicates_or_versions": dupe_out[:20],
        "note": "Counts only. A name is a candidate, not an entity: an agent decides what each thing is.",
    }

"""Link graph over the index: nodes, typed edges, neighbors, backlinks, shortest path."""
from __future__ import annotations

import json
from collections import deque

from .auth import Principal
from .index import Index


def _visible_nodes(idx: Index, who: Principal, business=None, type_=None, status=None, include_retired=True):
    sql = "SELECT path, uid, title, business, type, status, date, visibility, retired, frontmatter FROM notes"
    with idx.conn() as c:
        rows = c.execute(sql).fetchall()
    nodes = {}
    for r in rows:
        if not (who.can_read(r["path"]) and who.sees(r["visibility"])):
            continue
        if business and r["business"] != business:
            continue
        if type_ and r["type"] != type_:
            continue
        if status and r["status"] != status:
            continue
        if not include_retired and r["retired"]:
            continue
        nodes[r["path"]] = dict(r)
    return nodes


def _edges(idx: Index):
    with idx.conn() as c:
        return c.execute("SELECT src, dst, kind FROM edges WHERE dst IS NOT NULL AND src != dst").fetchall()


def graph(idx: Index, who: Principal, business=None, type=None, status=None, include_retired=True,
          center: str | None = None, depth: int = 2, max_nodes: int = 5000) -> dict:
    idx.sync_if_stale()
    nodes = _visible_nodes(idx, who, business, type, status, include_retired)
    edges = [(e["src"], e["dst"], e["kind"]) for e in _edges(idx) if e["src"] in nodes and e["dst"] in nodes]
    if center:
        if center not in nodes:
            return {"nodes": [], "edges": [], "error": "center not found or not visible"}
        keep = _bfs_set(center, edges, depth)
        nodes = {p: n for p, n in nodes.items() if p in keep}
        edges = [e for e in edges if e[0] in nodes and e[1] in nodes]
    degree: dict[str, int] = {}
    for s, d, _ in edges:
        degree[s] = degree.get(s, 0) + 1
        degree[d] = degree.get(d, 0) + 1
    out_nodes = []
    for p, n in sorted(nodes.items(), key=lambda kv: -degree.get(kv[0], 0))[:max_nodes]:
        hub = bool(json.loads(n["frontmatter"] or "{}").get("hub"))
        out_nodes.append({"id": n["uid"], "path": p, "title": n["title"], "business": n["business"],
                          "type": n["type"], "status": n["status"], "visibility": n["visibility"],
                          "date": n["date"], "degree": degree.get(p, 0), "hub": hub})
    ids = {n["path"]: n["id"] for n in out_nodes}
    seen, out_edges = set(), []
    for s, d, k in edges:
        if s in ids and d in ids and (s, d, k) not in seen:
            seen.add((s, d, k))
            out_edges.append({"source": ids[s], "target": ids[d], "kind": k})
    return {"nodes": out_nodes, "edges": out_edges, "truncated": len(nodes) > max_nodes}


def _bfs_set(center: str, edges, depth: int) -> set[str]:
    adj: dict[str, set[str]] = {}
    for s, d, _ in edges:
        adj.setdefault(s, set()).add(d)
        adj.setdefault(d, set()).add(s)
    seen, frontier = {center}, {center}
    for _ in range(max(0, depth)):
        frontier = {n for f in frontier for n in adj.get(f, ())} - seen
        seen |= frontier
        if not frontier:
            break
    return seen


def backlinks(idx: Index, who: Principal, path: str, include_retired: bool = False) -> list[dict]:
    idx.sync_if_stale()
    nodes = _visible_nodes(idx, who, include_retired=include_retired)
    with idx.conn() as c:
        rows = c.execute("SELECT src, kind FROM edges WHERE dst=?", (path,)).fetchall()
    out, seen = [], set()
    for r in rows:
        if r["src"] in nodes and (r["src"], r["kind"]) not in seen:
            seen.add((r["src"], r["kind"]))
            out.append({"path": r["src"], "title": nodes[r["src"]]["title"], "kind": r["kind"]})
    return out


def neighbors(idx: Index, who: Principal, path: str, depth: int = 1, include_retired: bool = False) -> dict:
    return graph(idx, who, center=path, depth=max(1, min(depth, 4)), include_retired=include_retired)


def shortest_path(idx: Index, who: Principal, a: str, b: str, include_retired: bool = False) -> dict:
    idx.sync_if_stale()
    nodes = _visible_nodes(idx, who, include_retired=include_retired)
    if a not in nodes or b not in nodes:
        return {"path": None, "error": "endpoint not found or not visible"}
    adj: dict[str, set[str]] = {}
    for e in _edges(idx):
        if e["src"] in nodes and e["dst"] in nodes:
            adj.setdefault(e["src"], set()).add(e["dst"])
            adj.setdefault(e["dst"], set()).add(e["src"])
    prev = {a: None}
    q = deque([a])
    while q:
        cur = q.popleft()
        if cur == b:
            break
        for nxt in adj.get(cur, ()):
            if nxt not in prev:
                prev[nxt] = cur
                q.append(nxt)
    if b not in prev:
        return {"path": None, "error": "no connection"}
    route, cur = [], b
    while cur is not None:
        route.append({"path": cur, "title": nodes[cur]["title"]})
        cur = prev[cur]
    route.reverse()
    return {"path": route, "hops": len(route) - 1}

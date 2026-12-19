"""HTTP + MCP end to end against a live server on a free port."""
import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from memserv.server import create_app
from memserv.service import MemoryService, Settings

FM = "---\nbusiness: shared\ntype: idea\nstatus: draft\ndate: 2026-12-16\n---\n# {t}\n\n{b}\n"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture
def live(vault, tmp_path):
    port = free_port()
    settings = Settings(vault=vault, state=tmp_path / "state", bind="127.0.0.1", port=port)
    svc = MemoryService(settings)
    tokens = {
        "admin": svc.tokens.create("admin", read=["**"], write=["**"], max_visibility="private", admin=True),
        "hermes": svc.tokens.create("hermes", read=["**"], write=["00 OS/08 Agent Output/**"]),
        "reader": svc.tokens.create("reader", read=["98 Administrative/**"], write=[]),
        "panel": svc.tokens.create("panel", operator=True),
    }
    server = uvicorn.Server(uvicorn.Config(create_app(svc, settings), host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        try:
            httpx.get(f"http://127.0.0.1:{port}/v1/health", timeout=0.5)
            break
        except Exception:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}", tokens, svc
    server.should_exit = True
    t.join(timeout=5)


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


def test_health_open_everything_else_needs_token(live):
    base, tokens, _ = live
    assert httpx.get(f"{base}/v1/health").json()["ok"] is True
    for path in ("/v1/search?q=x", "/v1/bootstrap", "/v1/graph", "/openapi.json", "/mcp"):
        assert httpx.get(base + path).status_code == 401, path
    assert httpx.get(f"{base}/v1/stats", headers=H("msv_wrong")).status_code == 401


def test_bootstrap_search_read(live):
    base, tokens, _ = live
    b = httpx.get(f"{base}/v1/bootstrap", headers=H(tokens["hermes"])).json()
    assert "Vault rules" in b["protocol"] and b["you_are"] == "hermes"
    r = httpx.get(f"{base}/v1/search", params={"q": "Watchdog sandbox"}, headers=H(tokens["hermes"])).json()
    assert r["results"][0]["path"].endswith("Watchdog Agent.md")
    n = httpx.get(f"{base}/v1/notes/98 Administrative/01 Projects/Watchdog Agent.md", headers=H(tokens["hermes"])).json()
    assert n["sha"] and "Docker" in n["content"]
    assert httpx.get(f"{base}/v1/notes/97 Personal/Private Thing.md", headers=H(tokens["hermes"])).status_code == 404


def test_scoped_reader_and_writer(live):
    base, tokens, _ = live
    assert httpx.get(f"{base}/v1/notes/01 Marketitive/MOC - Marketitive.md", headers=H(tokens["reader"])).status_code == 404
    body = {"path": "00 OS/08 Agent Output/x.md", "content": FM.format(t="X", b="hello")}
    assert httpx.post(f"{base}/v1/notes", json=body, headers=H(tokens["reader"])).status_code == 403
    assert httpx.post(f"{base}/v1/notes", json=body, headers=H(tokens["hermes"])).status_code == 200
    body2 = {"path": "01 Marketitive/x.md", "content": FM.format(t="X", b="hello")}
    assert httpx.post(f"{base}/v1/notes", json=body2, headers=H(tokens["hermes"])).status_code == 403
    secret = {"path": "00 OS/08 Agent Output/s.md", "content": FM.format(t="S", b="AKIA" + "ABCDEFGHIJKLMNOP")}
    assert httpx.post(f"{base}/v1/notes", json=secret, headers=H(tokens["hermes"])).status_code == 400


def test_graph_endpoint_shape(live):
    base, tokens, _ = live
    g = httpx.get(f"{base}/v1/graph", headers=H(tokens["hermes"])).json()
    assert g["nodes"] and g["edges"]
    n = g["nodes"][0]
    assert {"id", "path", "title", "business", "type", "status", "degree"} <= set(n)
    ids = {x["id"] for x in g["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in g["edges"])
    assert "97 Personal/Private Thing.md" not in {x["path"] for x in g["nodes"]}


def test_failed_auth_lockout(live):
    base, _, _ = live
    codes = [httpx.get(f"{base}/v1/stats", headers=H("msv_bad")).status_code for _ in range(12)]
    assert codes[0] == 401 and codes[-1] == 429


def test_sse_change_feed(live):
    base, tokens, svc = live
    with httpx.stream("GET", f"{base}/v1/changes", headers=H(tokens["hermes"]), timeout=10) as r:
        assert r.status_code == 200
        lines = r.iter_lines()
        first = next(l for l in lines if l.startswith("event:") or l.startswith("data:"))
        assert first.startswith("event: change")


def test_mcp_end_to_end(live):
    from mcp.client.streamable_http import streamable_http_client
    from mcp import ClientSession
    base, tokens, _ = live

    async def run():
        http = httpx.AsyncClient(headers=H(tokens["hermes"]), timeout=20)
        async with streamable_http_client(f"{base}/mcp", http_client=http) as (r, w, *_):
            async with ClientSession(r, w) as s:
                init = await s.initialize()
                assert "bootstrap" in (init.instructions or "")
                tools = {t.name for t in (await s.list_tools()).tools}
                assert {"bootstrap", "search", "read", "write_note", "log_session", "neighbors"} <= tools
                res = await s.call_tool("search", {"query": "Watchdog sandbox"})
                assert not res.is_error and "Watchdog Agent.md" in str(res.content)
                bad = await s.call_tool("write_note", {"path": "01 Marketitive/no.md", "content": FM.format(t="n", b="b")})
                assert bad.is_error and "may not write" in str(bad.content)
        await http.aclose()

    asyncio.run(run())


def test_mcp_rejects_without_token(live):
    base, _, _ = live
    r = httpx.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert r.status_code == 401


def test_dns_rebinding_host_rejected(live):
    base, tokens, _ = live
    r = httpx.post(f"{base}/mcp", headers={**H(tokens["hermes"]), "Host": "evil.example.com",
                                           "Accept": "application/json, text/event-stream"},
                   json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert r.status_code in (400, 403, 421)


def test_tool_annotations_declare_read_only(live):
    from mcp.client.streamable_http import streamable_http_client
    from mcp import ClientSession
    base, tokens, _ = live

    async def run():
        http = httpx.AsyncClient(headers=H(tokens["hermes"]), timeout=20)
        async with streamable_http_client(f"{base}/mcp", http_client=http) as (r, w, *_):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return {t.name: t.annotations for t in (await s.list_tools()).tools}
    ann = asyncio.run(run())
    for name in ("bootstrap", "search", "read", "list_notes", "backlinks", "neighbors", "graph_path", "stats"):
        assert ann[name].read_only_hint is True, name
    for name in ("write_note", "log_session", "feedback"):
        assert ann[name].read_only_hint is False and ann[name].destructive_hint is False, name
    assert not any("update" in n.lower() for n in ann)  # ops (check/apply update) is REST-only, never an MCP tool


def test_ops_endpoints_need_admin_or_operator(live, monkeypatch):
    base, tokens, _ = live
    monkeypatch.delenv("MEMSERV_SOURCE", raising=False)
    assert httpx.post(f"{base}/v1/ops/check-update", headers=H(tokens["hermes"])).status_code == 403
    assert httpx.post(f"{base}/v1/ops/apply-update", headers=H(tokens["reader"])).status_code == 403
    r = httpx.post(f"{base}/v1/ops/check-update", headers=H(tokens["panel"])).json()
    assert r == {"checked": False, "reason": "no source checkout configured (MEMSERV_SOURCE); "
                                             "set it in memserv.env, pointing at the git clone"}
    r = httpx.post(f"{base}/v1/ops/check-update", headers=H(tokens["admin"])).json()
    assert r["checked"] is False


def test_operator_token_cannot_read_or_write_notes(live):
    base, tokens, _ = live
    r = httpx.get(f"{base}/v1/search", params={"q": "Watchdog"}, headers=H(tokens["panel"])).json()
    assert r["abstained"] is True and r["results"] == []  # read=() on an operator token: nothing is visible
    body = {"path": "00 OS/08 Agent Output/x.md", "content": FM.format(t="X", b="hello")}
    assert httpx.post(f"{base}/v1/notes", json=body, headers=H(tokens["panel"])).status_code == 403

from pathlib import Path
"""3D graph viewer: static files are public but carry no data; the data stays behind tokens and visibility."""
import httpx

from test_server import H, live  # noqa: F401  (fixture reuse)


def test_ui_files_served_with_strict_headers(live):
    base, tokens, svc = live
    for name, kind in (("", "text/html"), ("app.js", "javascript"), ("vendor.js", "javascript"), ("md.js", "javascript"), ("md.js", "javascript"), ("style.css", "text/css")):
        r = httpx.get(f"{base}/ui/{name}")
        assert r.status_code == 200, name
        assert kind in r.headers["content-type"]
        csp = r.headers["content-security-policy"]
        assert "default-src 'none'" in csp and "connect-src 'self'" in csp and "frame-ancestors 'none'" in csp  # nobody may embed it by default
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["referrer-policy"] == "no-referrer"
    assert httpx.get(f"{base}/ui", follow_redirects=True).status_code == 200


def test_ui_allowlist_blocks_everything_else(live):
    base, *_ = live
    for bad in ("secret.txt", "..%2fserver.py", "%2e%2e/server.py", "LICENSE-three.md", "app.js.map"):
        assert httpx.get(f"{base}/ui/{bad}").status_code in (404, 401, 400), bad


def test_ui_static_files_contain_no_vault_data(live):
    base, tokens, svc = live
    with svc.index.conn() as c:
        titles = {r["title"] for r in c.execute("select title from notes")}
    assert len(titles) > 3  # the check below must actually compare against real titles
    body = "".join(httpx.get(f"{base}/ui/{n}").text for n in ("", "app.js", "style.css"))
    for t in titles:
        if len(t) > 8:
            assert t not in body


def test_data_still_needs_token_and_viewer_cap(live):
    base, tokens, svc = live
    assert httpx.get(f"{base}/v1/graph").status_code == 401
    assert httpx.get(f"{base}/v1/changes").status_code == 401
    ids = lambda tok: {n["path"] for n in httpx.get(f"{base}/v1/graph", headers=H(tok)).json()["nodes"]}  # noqa: E731
    internal = ids(tokens["hermes"])
    assert "97 Personal/Private Thing.md" not in internal  # private note hidden at the default cap
    assert "97 Personal/Private Thing.md" in ids(tokens["admin"])
    assert ids(tokens["reader"]) < internal  # path-scoped token sees a strict subset


def test_viewer_can_be_embedded_only_by_configured_origins(vault, tmp_path):
    from memserv.server import ui_headers
    from memserv.service import Settings
    off = Settings(vault=vault, state=tmp_path / "s")
    assert "frame-ancestors 'none'" in ui_headers(off)["Content-Security-Policy"]
    on = Settings(vault=vault, state=tmp_path / "s", frame_ancestors=("http://localhost:8123", "http://127.0.0.1:8123"))
    csp = ui_headers(on)["Content-Security-Policy"]
    assert "frame-ancestors http://localhost:8123 http://127.0.0.1:8123" in csp and "'none'" not in csp.split("frame-ancestors")[1]
    assert "script-src 'self'" in csp and "connect-src 'self'" in csp  # nothing else is loosened


def test_frame_ancestors_read_from_environment(monkeypatch, tmp_path):
    from memserv.service import Settings
    monkeypatch.setenv("MEMSERV_VAULT", str(tmp_path)); monkeypatch.setenv("MEMSERV_STATE", str(tmp_path / "s"))
    monkeypatch.setenv("MEMSERV_FRAME_ANCESTORS", "http://localhost:8123  http://127.0.0.1:8123")
    assert Settings.from_env().frame_ancestors == ("http://localhost:8123", "http://127.0.0.1:8123")


def test_lite_mode_is_opt_in_and_skips_the_heavy_effects():
    js = (Path(__file__).parent.parent / "src/memserv/ui/app.js").read_text()
    assert 'frag.get("lite") === "1"' in js          # only the fragment switches it on
    assert "if (LITE)" in js and "UnrealBloomPass" in js  # bloom sits on the non-lite branch

import httpx
import pytest

from test_server import H, live  # noqa: F401

ONT = ("---\nbusiness: shared\ntype: ontology\nstatus: proposed\ndate: 2026-12-18\nversion: {v}\n---\n"
       "# Ontology acme v{v}\n\n## In plain words\n\nYour folders mean this.\n\n## Open questions\n\n1. Is X right?\n")


def propose(base, tok, v=1, path=None):
    path = path or f"Ontology/Ontology v{v}.md"
    r = httpx.post(f"{base}/v1/notes", json={"path": path, "content": ONT.format(v=v)}, headers=H(tok))
    assert r.status_code == 200, r.text
    return path


def link(base, tok, path):
    r = httpx.post(f"{base}/v1/ontology/confirm-request", json={"path": path}, headers=H(tok))
    assert r.status_code == 200, r.text
    return r.json()["url"].rsplit("/", 1)[1]


@pytest.fixture
def setup(live):  # noqa: F811
    base, tokens, svc = live
    tokens["agent"] = svc.tokens.create("agent", read=["**"], write=["Ontology/**"])
    tokens["inhaber"] = svc.tokens.create("inhaber", read=["**"], role="admin")
    key = svc.tokens.set_confirm_key("inhaber")
    return base, tokens, svc, key


def test_person_confirms_in_the_browser(setup):
    base, tokens, svc, key = setup
    path = propose(base, tokens["agent"])
    nonce = link(base, tokens["agent"], path)
    page = httpx.get(f"{base}/confirm/{nonce}")                       # no token needed: a person opens it
    assert page.status_code == 200 and "Confirm how memserv" in page.text
    view = httpx.get(f"{base}/v1/confirm/{nonce}").json()
    assert view["version"] == 1 and "Your folders mean this" in view["content"]
    r = httpx.post(f"{base}/v1/confirm/{nonce}", json={"key": key})
    assert r.status_code == 200 and r.json()["confirmed_by"] == "inhaber"
    boot = httpx.get(f"{base}/v1/bootstrap", headers=H(tokens["agent"])).json()
    assert len(boot["ontologies"]) == 1 and boot["ontology_proposals"] == []
    # the link is spent
    assert httpx.post(f"{base}/v1/confirm/{nonce}", json={"key": key}).status_code == 410
    assert httpx.get(f"{base}/v1/confirm/{nonce}").status_code == 410


def test_agent_token_is_not_a_confirm_key(setup):
    base, tokens, svc, key = setup
    nonce = link(base, tokens["agent"], propose(base, tokens["agent"]))
    for wrong in (tokens["agent"], tokens["admin"], "cfk_" + "x" * 30):
        assert httpx.post(f"{base}/v1/confirm/{nonce}", json={"email": "x@y.test", "key": wrong}).status_code == 403
    assert httpx.post(f"{base}/v1/confirm/{nonce}", json={"key": ""}).status_code == 400
    assert svc.writer.ontologies()[0]["status"] == "proposed"


def test_link_locks_after_five_wrong_keys(setup):
    base, tokens, svc, key = setup
    nonce = link(base, tokens["agent"], propose(base, tokens["agent"]))
    for _ in range(5):
        assert httpx.post(f"{base}/v1/confirm/{nonce}", json={"email": "x@y.test", "key": "cfk_nope"}).status_code == 403
    assert httpx.post(f"{base}/v1/confirm/{nonce}", json={"key": key}).status_code == 410   # even the right key is dead now


def test_link_dies_when_the_proposal_changes(setup):
    base, tokens, svc, key = setup
    path = propose(base, tokens["agent"])
    nonce = link(base, tokens["agent"], path)
    sha = httpx.get(f"{base}/v1/notes/{path}", headers=H(tokens["agent"])).json()["sha"]
    httpx.post(f"{base}/v1/notes", json={"path": path, "content": ONT.format(v=1).replace("this.", "something else."),
                                         "mode": "replace", "expected_sha": sha}, headers=H(tokens["agent"]))
    r = httpx.post(f"{base}/v1/confirm/{nonce}", json={"key": key})
    assert r.status_code == 410 and "changed" in r.json()["error"]
    assert svc.writer.ontologies()[0]["status"] == "proposed"


def test_unknown_or_foreign_requests_are_refused(setup):
    base, tokens, svc, key = setup
    assert httpx.get(f"{base}/v1/confirm/not-a-link").status_code == 410
    # only ontology notes can get a link
    r = httpx.post(f"{base}/v1/ontology/confirm-request", json={"path": "98 Administrative/01 Projects/Watchdog Agent.md"},
                   headers=H(tokens["agent"]))
    assert r.status_code == 400
    # asking for a link needs a valid token
    assert httpx.post(f"{base}/v1/ontology/confirm-request", json={"path": "x"}).status_code == 401


def test_confirm_is_audited_without_the_key(setup):
    base, tokens, svc, key = setup
    nonce = link(base, tokens["agent"], propose(base, tokens["agent"]))
    httpx.post(f"{base}/v1/confirm/{nonce}", json={"key": key})
    audit = (svc.settings.state / "audit.jsonl").read_text()
    assert "confirm_page" in audit and "confirmed by inhaber" in audit and key not in audit and nonce not in audit


def test_empty_key_does_not_use_an_attempt(tmp_path):
    import inspect
    from memserv.service import MemoryService
    src = inspect.getsource(MemoryService.confirm_commit)
    assert 'strip()' in src and src.index('strip()') < src.index('wrong_key')


def test_company_view_is_served_without_inline_code(setup):
    base, tokens, svc, key = setup
    html = httpx.get(f"{base}/ui/company.html")
    js = httpx.get(f"{base}/ui/company.js")
    assert html.status_code == 200 and js.status_code == 200
    assert "<script>" not in html.text and " style=" not in html.text      # the content security policy forbids inline code and styles
    assert "script-src 'self'" in html.headers["content-security-policy"]
    assert "/v1/graph" in js.text and "mdRender" in js.text


def test_confirm_page_leads_to_the_company_map(setup):
    base, tokens, svc, key = setup
    assert "/ui/company.html" in httpx.get(f"{base}/ui/confirm.js").text

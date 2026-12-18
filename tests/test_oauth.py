import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from test_confirm import ONT, link, propose  # noqa: F401
from test_server import H, live  # noqa: F401

PHRASE = "blue harbour 42 lanterns"
EMAIL = "owner@acme.test"
CB = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


@pytest.fixture
def ctx(live):  # noqa: F811
    base, tokens, svc = live
    tokens["agent"] = svc.tokens.create("agent", read=["**"], write=["Ontology/**"])
    tokens["owner"] = svc.tokens.create("owner", read=["**"], write=["Notes/**"], admin=False, ingest=True, email=EMAIL, role="admin")
    svc.tokens.set_passphrase("owner", PHRASE)
    return base, tokens, svc


def register(base, uris=(CB,)):
    return httpx.post(f"{base}/oauth/register", json={"redirect_uris": list(uris), "client_name": "Claude"})


def params(cid, **over):
    p = {"response_type": "code", "client_id": cid, "redirect_uri": CB, "code_challenge": CHALLENGE,
         "code_challenge_method": "S256", "state": "xyz"}
    p.update(over)
    return p


def approve(base, cid, phrase=PHRASE, **over):
    return httpx.post(f"{base}/v1/oauth/approve", json={**params(cid, **over), "email": EMAIL, "passphrase": phrase})


def token(base, **form):
    return httpx.post(f"{base}/oauth/token", data=form)


def full_flow(base):
    cid = register(base).json()["client_id"]
    url = approve(base, cid).json()["redirect"]
    q = parse_qs(urlsplit(url).query)
    t = token(base, grant_type="authorization_code", code=q["code"][0], client_id=cid, redirect_uri=CB, code_verifier=VERIFIER)
    return cid, q, t


def test_discovery_documents(ctx):
    base, tokens, svc = ctx
    meta = httpx.get(f"{base}/.well-known/oauth-authorization-server").json()
    assert meta["code_challenge_methods_supported"] == ["S256"] and meta["authorization_response_iss_parameter_supported"] is True
    assert meta["registration_endpoint"].endswith("/oauth/register")
    res = httpx.get(f"{base}/.well-known/oauth-protected-resource/mcp").json()
    assert res["resource"].endswith("/mcp") and res["authorization_servers"] == [meta["issuer"]]
    r = httpx.post(f"{base}/mcp", json={})                                    # no token: tells the connector where to sign in
    assert r.status_code == 401 and "resource_metadata=" in r.headers["www-authenticate"]


def test_registration_only_for_known_connector_addresses(ctx):
    base, tokens, svc = ctx
    assert register(base).status_code == 201
    assert register(base, ["https://chatgpt.com/connector_platform_oauth_redirect"]).status_code == 201
    assert register(base, ["http://127.0.0.1:53210/callback"]).status_code == 201
    for bad in (["https://evil.example/cb"], ["https://claude.ai.evil.example/api/mcp/auth_callback"], [], ["http://evil.example/cb"]):
        assert register(base, bad).status_code == 400


def test_full_connector_flow_and_what_the_token_can_do(ctx):
    base, tokens, svc = ctx
    cid, q, t = full_flow(base)
    assert q["state"] == ["xyz"] and q["iss"][0].startswith("http") and t.status_code == 200
    body = t.json()
    assert body["token_type"] == "Bearer" and body["access_token"].startswith("mat_") and body["refresh_token"]
    h = {"Authorization": "Bearer " + body["access_token"]}
    assert httpx.get(f"{base}/v1/graph", headers=h).status_code == 200
    w = httpx.post(f"{base}/v1/notes", headers=h, json={"path": "Notes/a.md", "content": "---\nbusiness: shared\ntype: idea\nstatus: draft\ndate: 2026-12-18\n---\n# a\n"})
    assert w.status_code == 200                                               # writes inside the person's scope
    assert httpx.post(f"{base}/v1/notes", headers=h, json={"path": "Other/a.md", "content": "x"}).status_code in (403, 400)
    assert httpx.get(f"{base}/v1/ingest/state", headers=h).status_code == 403  # no bulk ingest through a connector


def test_code_is_single_use_and_bound(ctx):
    base, tokens, svc = ctx
    cid = register(base).json()["client_id"]
    code = parse_qs(urlsplit(approve(base, cid).json()["redirect"]).query)["code"][0]
    other = register(base).json()["client_id"]
    assert token(base, grant_type="authorization_code", code=code, client_id=other, redirect_uri=CB, code_verifier=VERIFIER).status_code == 400
    code = parse_qs(urlsplit(approve(base, cid).json()["redirect"]).query)["code"][0]
    assert token(base, grant_type="authorization_code", code=code, client_id=cid, redirect_uri=CB, code_verifier="w" * 64).status_code == 400   # wrong PKCE
    code = parse_qs(urlsplit(approve(base, cid).json()["redirect"]).query)["code"][0]
    assert token(base, grant_type="authorization_code", code=code, client_id=cid, redirect_uri=CB, code_verifier=VERIFIER).status_code == 200
    assert token(base, grant_type="authorization_code", code=code, client_id=cid, redirect_uri=CB, code_verifier=VERIFIER).status_code == 400   # spent


def test_approval_needs_the_right_passphrase_and_valid_request(ctx):
    base, tokens, svc = ctx
    cid = register(base).json()["client_id"]
    assert approve(base, cid, phrase="wrong wrong wrong").status_code == 401
    assert approve(base, cid, phrase=tokens["agent"]).status_code == 401       # an agent token is not a passphrase
    assert approve(base, cid, redirect_uri="https://evil.example/cb").status_code == 400
    assert approve(base, cid, code_challenge_method="plain").status_code == 400
    assert approve(base, "mc_unknown").status_code == 400
    assert httpx.get(f"{base}/oauth/authorize", params=params(cid)).status_code == 200


def test_refresh_rotates_and_reuse_revokes(ctx):
    base, tokens, svc = ctx
    cid, q, t = full_flow(base)
    r1 = t.json()["refresh_token"]
    t2 = token(base, grant_type="refresh_token", refresh_token=r1, client_id=cid)
    assert t2.status_code == 200 and t2.json()["refresh_token"] != r1
    h2 = {"Authorization": "Bearer " + t2.json()["access_token"]}
    assert httpx.get(f"{base}/v1/graph", headers=h2).status_code == 200
    assert token(base, grant_type="refresh_token", refresh_token=r1, client_id=cid).status_code == 200   # a retry right away is fine
    svc.oauth._data()  # noqa: B018
    import time
    from memserv import oauth as o
    d = svc.oauth._load()
    for rec in d["tokens"].values():
        if rec.get("used"):
            rec["used_at"] = time.time() - o.REUSE_GRACE - 5                                         # ... but not a minute later
    svc.oauth._save(d)
    assert token(base, grant_type="refresh_token", refresh_token=r1, client_id=cid).status_code == 400
    assert httpx.get(f"{base}/v1/graph", headers=h2).status_code == 401                                  # whole grant is dead


def test_revoking_a_person_ends_their_connectors(ctx):
    base, tokens, svc = ctx
    cid, q, t = full_flow(base)
    h = {"Authorization": "Bearer " + t.json()["access_token"]}
    assert httpx.get(f"{base}/v1/graph", headers=h).status_code == 200
    assert svc.oauth.revoke("owner") == 1
    assert httpx.get(f"{base}/v1/graph", headers=h).status_code == 401


def test_access_token_stops_when_the_persons_token_is_removed(ctx):
    base, tokens, svc = ctx
    cid, q, t = full_flow(base)
    h = {"Authorization": "Bearer " + t.json()["access_token"]}
    svc.tokens.revoke("owner")
    assert httpx.get(f"{base}/v1/graph", headers=h).status_code == 401

import time
import httpx
import pytest

from test_confirm import link, propose  # noqa: F401
from test_server import H, live  # noqa: F401

PHRASE = "blue harbour 42 lanterns"
EMAIL = "owner@acme.test"


@pytest.fixture
def people(live):  # noqa: F811
    base, tokens, svc = live
    tokens["agent"] = svc.tokens.create("agent", read=["**"], write=["Ontology/**"])
    tokens["owner"] = svc.tokens.create("owner", read=["Nordlicht/**", "Ontology/**"], write=["Ontology/**"], email=EMAIL, role="admin")
    return base, tokens, svc


def setup_link(svc, name="owner"):
    return svc.make_setup_link(name).rsplit("/", 1)[1]


def test_setup_link_lets_the_person_choose_a_passphrase_once(people):
    base, tokens, svc = people
    nonce = setup_link(svc)
    assert httpx.get(f"{base}/setup/{nonce}").status_code == 200                      # a person opens it, no token
    assert httpx.get(f"{base}/v1/setup/{nonce}").json()["name"] == "owner"
    assert httpx.post(f"{base}/v1/setup/{nonce}", json={"passphrase": "short", "again": "short"}).status_code == 400
    assert httpx.post(f"{base}/v1/setup/{nonce}", json={"passphrase": PHRASE, "again": PHRASE + "x"}).status_code == 400
    r = httpx.post(f"{base}/v1/setup/{nonce}", json={"passphrase": PHRASE, "again": PHRASE})
    assert r.status_code == 200 and "memserv_session=" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"]
    assert httpx.post(f"{base}/v1/setup/{nonce}", json={"passphrase": PHRASE, "again": PHRASE}).status_code == 410   # spent
    assert next(t for t in svc.tokens.list() if t["name"] == "owner")["has_passphrase"] is True
    assert PHRASE not in (svc.settings.state / "tokens.json").read_text()             # only a salted hash is stored


def test_the_same_passphrase_is_fine_for_two_people_login_uses_the_email(people):
    base, tokens, svc = people
    tokens["anna"] = svc.tokens.create("anna", email="anna@acme.test")
    assert svc.tokens.set_passphrase("owner", PHRASE) is None and svc.tokens.set_passphrase("anna", PHRASE) is None
    assert httpx.post(f"{base}/v1/login", json={"email": "anna@acme.test", "passphrase": PHRASE}).status_code == 200
    assert svc.tokens.verify_login(EMAIL, PHRASE) == "owner" and svc.tokens.verify_login("anna@acme.test", PHRASE) == "anna"
    assert svc.tokens.verify_login("anna@acme.test", "something else entirely") is None      # nothing reveals who else uses it


def test_signed_in_person_reads_but_never_writes(people):
    base, tokens, svc = people
    svc.tokens.set_passphrase("owner", PHRASE)
    propose(base, tokens["agent"])
    with httpx.Client(base_url=base) as c:
        assert c.get("/v1/graph").status_code == 401                                   # no session yet
        assert c.post("/v1/login", json={"email": EMAIL, "passphrase": "wrong wrong wrong"}).status_code == 401
        assert c.post("/v1/login", json={"email": EMAIL, "passphrase": PHRASE}).status_code == 200
        assert c.get("/v1/me").json()["name"] == "owner"
        g = c.get("/v1/graph")
        assert g.status_code == 200 and {n["path"] for n in g.json()["nodes"]} == {"Ontology/Ontology v1.md"}
        assert c.post("/v1/notes", json={"path": "Ontology/x.md", "content": "x"}).status_code == 401   # cookie cannot write
        assert c.post("/mcp", json={}).status_code == 401                                              # nor reach the agent endpoint
        c.post("/v1/logout")
        assert c.get("/v1/graph").status_code == 401


def test_session_respects_the_persons_own_scope(people):
    base, tokens, svc = people
    svc.tokens.set_passphrase("owner", PHRASE)
    httpx.post(f"{base}/v1/notes", json={"path": "Secret/a.md", "content": "---\nbusiness: shared\n---\n# a\n"},
               headers=H(tokens["admin"]))
    with httpx.Client(base_url=base) as c:
        c.post("/v1/login", json={"email": EMAIL, "passphrase": PHRASE})
        assert c.get("/v1/notes/Secret/a.md").status_code in (403, 404)


def test_login_locks_after_ten_wrong_passphrases(people):
    base, tokens, svc = people
    svc.tokens.set_passphrase("owner", PHRASE)
    codes = [httpx.post(f"{base}/v1/login", json={"email": EMAIL, "passphrase": f"wrong passphrase {i}"}).status_code for i in range(12)]
    assert codes[:10] == [401] * 10 and codes[10:] == [429, 429]
    assert httpx.post(f"{base}/v1/login", json={"email": EMAIL, "passphrase": PHRASE}).status_code == 429   # even the right one waits


def test_an_agent_token_is_not_a_passphrase(people):
    base, tokens, svc = people
    svc.tokens.set_passphrase("owner", PHRASE)
    assert httpx.post(f"{base}/v1/login", json={"email": EMAIL, "passphrase": tokens["agent"]}).status_code == 401


def test_confirming_with_the_passphrase_signs_the_person_in(people):
    base, tokens, svc = people
    svc.tokens.set_passphrase("owner", PHRASE)
    nonce = link(base, tokens["agent"], propose(base, tokens["agent"]))
    assert httpx.post(f"{base}/v1/confirm/{nonce}", json={"email": EMAIL, "key": "not my passphrase"}).status_code == 403
    with httpx.Client(base_url=base) as c:
        r = c.post(f"/v1/confirm/{nonce}", json={"email": EMAIL, "key": PHRASE})
        assert r.status_code == 200 and r.json()["confirmed_by"] == "owner"
        assert c.get("/v1/me").json()["name"] == "owner"                               # the map opens without another prompt


def test_the_older_confirm_key_still_works(people):
    base, tokens, svc = people
    key = svc.tokens.set_confirm_key("owner")
    nonce = link(base, tokens["agent"], propose(base, tokens["agent"]))
    assert httpx.post(f"{base}/v1/confirm/{nonce}", json={"key": key}).status_code == 200


def test_setup_link_for_an_unknown_person_is_refused(people):
    base, tokens, svc = people
    from memserv.write import WriteError
    with pytest.raises(WriteError):
        svc.make_setup_link("nobody")


# ---- roles, join and invites ------------------------------------------------------------------------------------

def make_invite(svc, **kw):
    link, iid = svc.make_invite("owner", **kw)
    return link.rsplit("/", 1)[1], iid


def join(base, nonce, name="Anna Beispiel", email="anna@acme.test", p1="green kettle 77 morning", p2=None):
    return httpx.post(f"{base}/v1/join/{nonce}", json={"name": name, "email": email, "passphrase": p1, "again": p2 or p1})


def test_join_creates_a_user_with_limited_rights_and_signs_in(people):
    base, tokens, svc = people
    nonce, _ = make_invite(svc)
    assert httpx.get(f"{base}/join/{nonce}").status_code == 200
    r = join(base, nonce)
    assert r.status_code == 200 and "memserv_session" in r.cookies
    me = next(t for t in svc.tokens.list() if t["email"] == "anna@acme.test")
    assert me["role"] == "user" and me["has_passphrase"] and not me["admin"] and not me["ingest"]
    assert svc.tokens.agent_principal(me["name"]).can_write("Agent Output/x.md")
    assert not svc.tokens.agent_principal(me["name"]).can_write("Ontology/x.md")


def test_join_rejects_bad_input_without_revealing_existing_emails(people):
    base, tokens, svc = people
    nonce, _ = make_invite(svc)
    assert join(base, nonce, p2="different passphrase here").status_code == 400
    assert join(base, nonce, p1="short").status_code == 400
    assert join(base, nonce, email="not-an-email").status_code == 400
    taken = join(base, nonce, email=EMAIL)
    assert taken.status_code == 400 and "owner@acme.test" not in taken.text


def test_invite_expires_fills_up_and_can_be_ended(people):
    base, tokens, svc = people
    nonce, iid = make_invite(svc, max_uses=1)
    assert join(base, nonce).status_code == 200
    assert join(base, nonce, name="Bob", email="bob@acme.test").status_code == 410       # use limit reached
    n2, i2 = make_invite(svc)
    assert svc.invites.revoke(i2) and httpx.get(f"{base}/v1/join/{n2}").status_code == 410
    n3, _ = make_invite(svc, days=1)
    assert svc.invites.get(n3, now=time.time() + 2 * 86400) is None                        # expired
    assert httpx.get(f"{base}/v1/join/nope").status_code == 410


def test_only_an_admin_can_confirm(people):
    base, tokens, svc = people
    nonce, _ = make_invite(svc)
    join(base, nonce)
    assert svc.tokens.confirmer("anna@acme.test", "green kettle 77 morning") == "Anna Beispiel"
    assert svc.tokens.role_of("Anna Beispiel") == "user" and svc.tokens.role_of("owner") == "admin"
    svc.tokens.set_passphrase("owner", PHRASE)
    assert svc.tokens.set_role("owner", "user")        # refused: the last admin stays
    assert svc.tokens.set_role("Anna Beispiel", "admin") is None
    assert svc.tokens.set_role("owner", "user") is None

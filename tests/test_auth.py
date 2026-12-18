import json
import os
import stat

import pytest

from memserv.auth import FailureLimiter, TokenStore


def test_token_roundtrip_and_hash_only(tmp_path):
    ts = TokenStore(tmp_path / "t.json")
    tok = ts.create("hermes", read=["**"], write=["00 OS/08 Agent Output/**"])
    assert tok.startswith("msv_")
    assert tok not in (tmp_path / "t.json").read_text()
    assert stat.S_IMODE(os.stat(tmp_path / "t.json").st_mode) == 0o600
    p = ts.verify(tok)
    assert p and p.name == "hermes" and p.can_write("00 OS/08 Agent Output/x.md") and not p.can_write("x.md")
    assert ts.verify(tok + "x") is None and ts.verify("") is None and ts.verify(None) is None


def test_revoke(tmp_path):
    ts = TokenStore(tmp_path / "t.json")
    tok = ts.create("a")
    assert ts.revoke("a") and ts.verify(tok) is None and not ts.revoke("a")


def test_duplicate_and_bad_visibility(tmp_path):
    ts = TokenStore(tmp_path / "t.json")
    ts.create("a")
    with pytest.raises(ValueError):
        ts.create("a")
    with pytest.raises(ValueError):
        ts.create("b", max_visibility="secret")


def test_list_never_shows_hash(tmp_path):
    ts = TokenStore(tmp_path / "t.json")
    ts.create("a")
    assert "hash" not in json.dumps(ts.list())


def test_limiter():
    lim = FailureLimiter(max_failures=3, window=10)
    for i in range(3):
        assert not lim.blocked("ip", now=i)
        lim.fail("ip", now=i)
    assert lim.blocked("ip", now=3)
    assert not lim.blocked("ip", now=100)
    assert not lim.blocked("other", now=3)


def test_update_scopes_keeps_token_valid(tmp_path):
    ts = TokenStore(tmp_path / "t.json")
    tok = ts.create("a", write=[])
    assert not ts.verify(tok).can_write("x.md")
    assert ts.update("a", write=["**"], max_visibility="private")
    p = ts.verify(tok)
    assert p.can_write("x.md") and p.max_visibility == "private"
    assert not ts.update("nope", write=["**"])
    with pytest.raises(ValueError):
        ts.update("a", max_visibility="secret")

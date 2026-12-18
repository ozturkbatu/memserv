"""OAuth 2.1 authorization server for remote MCP connectors (ChatGPT, Claude.ai).

A person approves a connector on a page of ours by entering their passphrase. The connector then gets a short-lived access
token and a rotating refresh token. Access acts as that person's own agent scopes (never admin, never bulk ingest).
PKCE (S256) is required; clients register dynamically, but only with redirect addresses of the known connectors.
Only hashes of codes and tokens are stored.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time
from urllib.parse import urlsplit

from .people import _Store, _h

CODE_TTL = 300
ACCESS_TTL = 3600
REFRESH_TTL = 30 * 86400
REUSE_GRACE = 60          # seconds: a retry or a parallel request with the same refresh token is not theft
ALLOWED_REDIRECTS = (
    re.compile(r"^https://claude\.(ai|com)/api/mcp/auth_callback$"),
    re.compile(r"^https://chatgpt\.com/connector_platform_oauth_redirect$"),
    re.compile(r"^https://chatgpt\.com/connector/oauth/[A-Za-z0-9_-]{1,80}$"),
    re.compile(r"^http://(localhost|127\.0\.0\.1)(:[0-9]{1,5})?(/[^\s]*)?$"),   # Claude Code and other local clients
)


class OAuthError(Exception):
    def __init__(self, error: str, description: str = "", status: int = 400):
        super().__init__(description or error)
        self.error, self.description, self.status = error, description, status


def redirect_allowed(uri: str) -> bool:
    return any(p.match(uri) for p in ALLOWED_REDIRECTS)


def _pkce_ok(verifier: str, challenge: str) -> bool:
    if not (43 <= len(verifier) <= 128):
        return False
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii", "ignore")).digest()).rstrip(b"=").decode()
    return hmac.compare_digest(digest, challenge)


class OAuth(_Store):
    def _data(self) -> dict:
        d = self._load()
        for k in ("clients", "codes", "tokens", "grants"):
            d.setdefault(k, {})
        return d

    # ---- registration -----------------------------------------------------------------------------
    def register(self, redirect_uris: list, name: str) -> dict:
        if not redirect_uris or not isinstance(redirect_uris, list) or len(redirect_uris) > 5:
            raise OAuthError("invalid_redirect_uri", "redirect_uris is required (at most five)")
        for u in redirect_uris:
            if not isinstance(u, str) or not redirect_allowed(u):
                raise OAuthError("invalid_redirect_uri", "this redirect address is not allowed")
        cid = "mc_" + secrets.token_urlsafe(18)
        rec = {"redirect_uris": redirect_uris, "name": (name or "connector")[:80], "created": time.time()}
        with self._lock:
            d = self._data()
            if len(d["clients"]) >= 500:   # open registration must not grow without bound
                oldest = sorted(d["clients"], key=lambda k: d["clients"][k]["created"])[:100]
                for k in oldest:
                    d["clients"].pop(k)
            d["clients"][cid] = rec
            self._save(d)
        return {"client_id": cid, **rec}

    def client(self, cid: str) -> dict | None:
        return self._data()["clients"].get(cid)

    # ---- authorization code -----------------------------------------------------------------------
    def make_code(self, cid: str, redirect_uri: str, challenge: str, name: str, resource: str, now: float | None = None) -> str:
        now = time.time() if now is None else now
        code = secrets.token_urlsafe(32)
        with self._lock:
            d = self._data()
            d["codes"] = {k: v for k, v in d["codes"].items() if v["exp"] > now}
            d["codes"][_h(code)] = {"client_id": cid, "redirect_uri": redirect_uri, "challenge": challenge, "name": name,
                                    "resource": resource, "exp": now + CODE_TTL}
            self._save(d)
        return code

    def _issue(self, d: dict, gid: str, now: float) -> dict:
        access, refresh = "mat_" + secrets.token_urlsafe(32), "mrt_" + secrets.token_urlsafe(32)
        d["tokens"][_h(access)] = {"kind": "access", "grant": gid, "exp": now + ACCESS_TTL}
        d["tokens"][_h(refresh)] = {"kind": "refresh", "grant": gid, "exp": now + REFRESH_TTL}
        return {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_TTL, "refresh_token": refresh, "scope": "memory"}

    def exchange_code(self, code: str, cid: str, redirect_uri: str, verifier: str, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        with self._lock:
            d = self._data()
            rec = d["codes"].pop(_h(code or ""), None)       # single use: gone whatever happens next
            if rec is None or rec["exp"] <= now:
                raise OAuthError("invalid_grant", "the code is unknown, used or expired")
            if rec["client_id"] != cid or rec["redirect_uri"] != redirect_uri:
                raise OAuthError("invalid_grant", "the code was issued to a different client or redirect address")
            if not _pkce_ok(verifier or "", rec["challenge"]):
                raise OAuthError("invalid_grant", "PKCE verification failed")
            gid = "g_" + secrets.token_urlsafe(10)
            d["grants"][gid] = {"name": rec["name"], "client_id": cid, "resource": rec["resource"], "created": now, "revoked": False}
            out = self._issue(d, gid, now)
            self._save(d)
        return out

    def refresh(self, refresh_token: str, cid: str, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        with self._lock:
            d = self._data()
            rec = d["tokens"].get(_h(refresh_token or ""))
            if rec is None or rec["kind"] != "refresh" or rec["exp"] <= now:
                raise OAuthError("invalid_grant", "the refresh token is unknown or expired")
            grant = d["grants"].get(rec["grant"])
            if not grant or grant["revoked"] or grant["client_id"] != cid:
                raise OAuthError("invalid_grant", "this authorization was revoked")
            if rec.get("used") and now - rec.get("used_at", 0) > REUSE_GRACE:   # a spent token came back later: someone copied it
                grant["revoked"] = True
                self._save(d)
                raise OAuthError("invalid_grant", "refresh token reuse detected; the authorization was revoked")
            if not rec.get("used"):
                rec["used"], rec["used_at"] = True, now
            out = self._issue(d, rec["grant"], now)
            d["tokens"] = {k: v for k, v in d["tokens"].items() if v["exp"] > now}
            self._save(d)
        return out

    # ---- use and control --------------------------------------------------------------------------
    def verify_access(self, token: str | None, now: float | None = None) -> str | None:
        """Name of the person this access token acts for, or None."""
        if not token or not token.startswith("mat_"):
            return None
        now = time.time() if now is None else now
        d = self._data()
        rec = d["tokens"].get(_h(token))
        if not rec or rec["kind"] != "access" or rec["exp"] <= now:
            return None
        grant = d["grants"].get(rec["grant"])
        return grant["name"] if grant and not grant["revoked"] else None

    def revoke(self, name: str) -> int:
        with self._lock:
            d = self._data()
            n = 0
            for g in d["grants"].values():
                if g["name"] == name and not g["revoked"]:
                    g["revoked"] = True
                    n += 1
            self._save(d)
        return n

    def list(self) -> list[dict]:
        d = self._data()
        return [{"name": g["name"], "client": (d["clients"].get(g["client_id"]) or {}).get("name", "?"),
                 "created": g["created"], "revoked": g["revoked"]} for g in d["grants"].values()]

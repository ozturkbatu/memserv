"""One-time setup links and browser sessions for people (not agents).

A setup link is made by the operator and sent to the person in a chat. Opening it lets them choose a passphrase.
A session is what the browser holds after a passphrase was entered: read-only access to what the person may read.
Only hashes are stored.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path

SETUP_TTL = 48 * 3600
SESSION_TTL = 12 * 3600


def _h(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class _Store:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)


class SetupLinks(_Store):
    def create(self, name: str, now: float | None = None) -> str:
        now = time.time() if now is None else now
        nonce = secrets.token_urlsafe(24)
        with self._lock:
            data = {k: v for k, v in self._load().items() if v["expires"] > now and not v.get("used")}
            data = {k: v for k, v in data.items() if v["name"] != name}   # a new link replaces an older open one
            data[_h(nonce)] = {"name": name, "expires": now + SETUP_TTL}
            self._save(data)
        return nonce

    def get(self, nonce: str, now: float | None = None) -> dict | None:
        now = time.time() if now is None else now
        rec = self._load().get(_h(nonce))
        return None if not rec or rec["expires"] <= now or rec.get("used") else rec

    def use(self, nonce: str) -> None:
        with self._lock:
            data = self._load()
            if _h(nonce) in data:
                data[_h(nonce)]["used"] = True
                self._save(data)


class Sessions(_Store):
    def create(self, name: str, now: float | None = None) -> str:
        now = time.time() if now is None else now
        sid = secrets.token_urlsafe(32)
        with self._lock:
            data = {k: v for k, v in self._load().items() if v["expires"] > now}
            data[_h(sid)] = {"name": name, "expires": now + SESSION_TTL}
            self._save(data)
        return sid

    def get(self, sid: str | None, now: float | None = None) -> str | None:
        if not sid:
            return None
        now = time.time() if now is None else now
        rec = self._load().get(_h(sid))
        return rec["name"] if rec and rec["expires"] > now else None

    def delete(self, sid: str | None) -> None:
        if not sid:
            return
        with self._lock:
            data = self._load()
            if data.pop(_h(sid), None) is not None:
                self._save(data)

    def revoke_person(self, name: str) -> int:
        """End every signed-in browser session for one person (their passphrase just changed)."""
        with self._lock:
            data = self._load()
            keep = {k: v for k, v in data.items() if v["name"] != name}
            self._save(keep)
        return len(data) - len(keep)


INVITE_DAYS = 7
INVITE_MAX_USES = 25


class Invites(_Store):
    """Team invite links: one link many colleagues can use. Controls: it expires, it has a use limit, an admin can end it."""

    def create(self, created_by: str, days: int = INVITE_DAYS, max_uses: int = INVITE_MAX_USES, now: float | None = None) -> tuple[str, str]:
        now = time.time() if now is None else now
        days, max_uses = max(1, min(int(days), 30)), max(1, min(int(max_uses), 200))
        nonce = secrets.token_urlsafe(24)
        iid = _h(nonce)[:8]
        with self._lock:
            data = self._load()
            data[_h(nonce)] = {"id": iid, "by": created_by, "created": now, "expires": now + days * 86400,
                               "max_uses": max_uses, "joined": [], "revoked": False}
            self._save(data)
        return nonce, iid

    def get(self, nonce: str, now: float | None = None) -> dict | None:
        now = time.time() if now is None else now
        rec = self._load().get(_h(nonce))
        if not rec or rec["revoked"] or rec["expires"] <= now or len(rec["joined"]) >= rec["max_uses"]:
            return None
        return rec

    def record_join(self, nonce: str, name: str, email: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            data = self._load()
            rec = data.get(_h(nonce))
            if rec:
                rec["joined"].append({"name": name, "email": email, "at": now})
                self._save(data)

    def revoke(self, iid: str) -> bool:
        with self._lock:
            data = self._load()
            for rec in data.values():
                if rec["id"] == iid and not rec["revoked"]:
                    rec["revoked"] = True
                    self._save(data)
                    return True
        return False

    def list(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        out = []
        for rec in self._load().values():
            live = not rec["revoked"] and rec["expires"] > now and len(rec["joined"]) < rec["max_uses"]
            out.append({"id": rec["id"], "by": rec["by"], "expires": rec["expires"], "uses": len(rec["joined"]),
                        "max_uses": rec["max_uses"], "live": live, "revoked": rec["revoked"]})
        return sorted(out, key=lambda r: -r["expires"])

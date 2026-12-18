"""One-time confirm links for ontology proposals.

An agent asks for a link; a person opens it in a browser, enters their own confirm key (a secret the agent never
holds) and confirms. The link is bound to the exact text of the proposal: if the note changes, the link dies.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path

TTL_SECONDS = 48 * 3600
MAX_WRONG_KEYS = 5


def _h(nonce: str) -> str:
    return hashlib.sha256(nonce.encode("utf-8")).hexdigest()


class ConfirmLinks:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)

    def create(self, path: str, sha: str, requested_by: str, now: float | None = None) -> tuple[str, float]:
        now = time.time() if now is None else now
        nonce = secrets.token_urlsafe(24)
        with self._lock:
            data = {k: v for k, v in self._load().items() if v["expires"] > now and not v.get("used")}
            data[_h(nonce)] = {"path": path, "sha": sha, "by": requested_by, "expires": now + TTL_SECONDS, "wrong": 0}
            self._save(data)
        return nonce, now + TTL_SECONDS

    def get(self, nonce: str, now: float | None = None) -> dict | None:
        """The live link, or None if unknown, expired, used or locked."""
        now = time.time() if now is None else now
        rec = self._load().get(_h(nonce))
        if not rec or rec["expires"] <= now or rec.get("used") or rec["wrong"] >= MAX_WRONG_KEYS:
            return None
        return rec

    def wrong_key(self, nonce: str) -> int:
        with self._lock:
            data = self._load()
            rec = data.get(_h(nonce))
            if not rec:
                return 0
            rec["wrong"] += 1
            self._save(data)
            return rec["wrong"]

    def use(self, nonce: str, by: str) -> None:
        with self._lock:
            data = self._load()
            rec = data.get(_h(nonce))
            if rec:
                rec["used"] = True
                rec["used_by"] = by
                self._save(data)

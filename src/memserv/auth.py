"""Per-client tokens with scopes. Tokens are stored as SHA-256 hashes; the plaintext is shown once."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re

_PASSPHRASE_WORDS = ("harbor", "lantern", "cedar", "ferry", "meadow", "quartz", "willow", "basin",
                      "copper", "granite", "orbit", "velvet", "timber", "cobalt", "ridge", "ember")


def random_passphrase() -> str:
    """A fresh, easy-to-read passphrase for an account nobody has chosen one for yet."""
    return " ".join(secrets.choice(_PASSPHRASE_WORDS) for _ in range(5)) + " " + str(secrets.randbelow(900) + 100)
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .policy import VISIBILITY_ORDER, match_any


@dataclass(frozen=True)
class Principal:
    name: str
    read: tuple[str, ...] = ("**",)
    write: tuple[str, ...] = ()
    max_visibility: str = "internal"
    admin: bool = False
    ingest: bool = False      # may upload and delete derived (ingested) notes in bulk
    operator: bool = False    # may call only the ops endpoints (check/apply update); never notes, never people
    exclusive: bool = False   # a second write from this same token while one is still in flight is refused, not queued

    def can_read(self, path: str) -> bool:
        return match_any(path, self.read)

    def can_write(self, path: str) -> bool:
        return match_any(path, self.write)

    def sees(self, visibility: str) -> bool:
        return VISIBILITY_ORDER.get(visibility, 99) <= VISIBILITY_ORDER[self.max_visibility]


LOCAL_ADMIN = Principal("local-cli", read=("**",), write=("**",), max_visibility="private", admin=True)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _pw_hash(phrase: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(phrase.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$" + salt.hex() + "$" + h.hex()


def _pw_check(phrase: str, stored: str) -> bool:
    try:
        _, salt, want = stored.split("$")
        h = hashlib.scrypt(phrase.encode("utf-8"), salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(h.hex(), want)
    except ValueError:
        return False


class TokenStore:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> list[dict]:
        if not self.path.exists():
            return []
        return json.loads(self.path.read_text(encoding="utf-8")).get("tokens", [])

    def _save(self, tokens: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"tokens": tokens}, f, indent=2)
        os.replace(tmp, self.path)

    def create(self, name: str, read=("**",), write=(), max_visibility="internal", admin=False, ingest=False,
               email: str | None = None, role: str | None = None, operator: bool = False,
               exclusive: bool = False) -> str:
        if max_visibility not in VISIBILITY_ORDER:
            raise ValueError(f"unknown visibility {max_visibility!r}")
        with self._lock:
            tokens = self._load()
            if any(t["name"] == name for t in tokens):
                raise ValueError(f"token name {name!r} already exists")
            token = "msv_" + secrets.token_urlsafe(32)
            tokens.append({
                "name": name, "hash": _hash(token), "read": list(read), "write": list(write),
                "max_visibility": max_visibility, "admin": bool(admin), "ingest": bool(ingest),
                "operator": bool(operator), "exclusive": bool(exclusive),
                "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            if email:
                tokens[-1]["email"] = email.strip().lower()
            if role:
                tokens[-1]["role"] = role
            self._save(tokens)
        return token

    def update(self, name: str, read=None, write=None, max_visibility=None, admin=None, ingest=None,
               email=None, role=None, operator=None, exclusive=None) -> bool:
        """Change scopes of an existing token. The token itself stays valid."""
        if max_visibility is not None and max_visibility not in VISIBILITY_ORDER:
            raise ValueError(f"unknown visibility {max_visibility!r}")
        with self._lock:
            tokens = self._load()
            for t in tokens:
                if t["name"] == name:
                    if read is not None: t["read"] = list(read)
                    if write is not None: t["write"] = list(write)
                    if max_visibility is not None: t["max_visibility"] = max_visibility
                    if admin is not None: t["admin"] = bool(admin)
                    if ingest is not None: t["ingest"] = bool(ingest)
                    if email is not None: t["email"] = email.strip().lower()
                    if role is not None: t["role"] = role
                    if operator is not None: t["operator"] = bool(operator)
                    if exclusive is not None: t["exclusive"] = bool(exclusive)
                    self._save(tokens)
                    return True
        return False

    def revoke(self, name: str) -> bool:
        with self._lock:
            tokens = self._load()
            kept = [t for t in tokens if t["name"] != name]
            if len(kept) == len(tokens):
                return False
            self._save(kept)
            return True

    def list(self) -> list[dict]:
        return [{**{k: v for k, v in t.items() if k not in ("hash", "confirm_hash", "passphrase_hash")},
                 "has_confirm_key": bool(t.get("confirm_hash")), "has_passphrase": bool(t.get("passphrase_hash")),
                 "role": t.get("role") or "user", "email": t.get("email", ""), "operator": bool(t.get("operator")),
                 "exclusive": bool(t.get("exclusive"))}
                for t in self._load()]

    # ---- confirm key: a second secret that belongs to a person, never given to an agent ----
    def set_confirm_key(self, name: str) -> str | None:
        """Create (or replace) the person's confirm key. Shown once. Used only on the browser confirm page."""
        key = "cfk_" + secrets.token_urlsafe(24)
        with self._lock:
            tokens = self._load()
            for t in tokens:
                if t["name"] == name:
                    t["confirm_hash"] = _hash(key)
                    self._save(tokens)
                    return key
        return None

    def confirmer(self, identifier: str | None, key: str | None) -> str | None:
        """Name of the person this secret belongs to: their passphrase with their email, or an older confirm key."""
        if not key:
            return None
        if key.startswith("cfk_"):
            h, found = _hash(key), None
            for t in self._load():
                if t.get("confirm_hash") and hmac.compare_digest(t["confirm_hash"], h):
                    found = t["name"]
            return found
        return self.verify_login(identifier, key)

    # ---- passphrase: chosen by the person through a setup link; one login for the browser (confirm page, map) ----
    MIN_PASSPHRASE = 12

    def set_passphrase(self, name: str, phrase: str) -> str | None:
        """Store the person's passphrase (hashed, salted, slow). Returns an error text, or None when done."""
        phrase = (phrase or "").strip()
        if len(phrase) < self.MIN_PASSPHRASE:
            return f"Use at least {self.MIN_PASSPHRASE} characters. A short sentence works well."
        with self._lock:
            tokens = self._load()
            for t in tokens:
                if t["name"] == name:
                    t["passphrase_hash"] = _pw_hash(phrase)
                    self._save(tokens)
                    return None
        return "No such person."

    _DUMMY = None

    def find_person(self, identifier: str | None) -> dict | None:
        ident = (identifier or "").strip().lower()
        if not ident:
            return None
        for t in self._load():
            if t.get("email", "").lower() == ident or t["name"].lower() == ident:
                return t
        return None

    def verify_login(self, identifier: str | None, phrase: str | None) -> str | None:
        """Name of the person when email (or name) and passphrase match. Costs the same whether or not the person exists."""
        rec = self.find_person(identifier)
        phrase = (phrase or "").strip()
        if rec is None or not rec.get("passphrase_hash"):
            if TokenStore._DUMMY is None:
                TokenStore._DUMMY = _pw_hash("dummy passphrase for timing")
            _pw_check(phrase, TokenStore._DUMMY)
            return None
        return rec["name"] if _pw_check(phrase, rec["passphrase_hash"]) else None

    def role_of(self, name: str) -> str:
        for t in self._load():
            if t["name"] == name:
                return t.get("role") or "user"
        return "user"

    def add_person(self, name: str, email: str, passphrase: str, role: str, read, write, max_visibility="internal") -> str | None:
        """Create a person who signs in through the browser and connectors. Returns an error text, or None when done."""
        name, email = name.strip(), email.strip().lower()
        if role not in ("admin", "user"):
            return "role must be admin or user"
        if not name or len(name) > 60 or any(ord(c) < 32 for c in name):
            return "Please enter your name."
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 120:
            return "Please enter a valid email address."
        err = None
        if len(passphrase.strip()) < self.MIN_PASSPHRASE:
            return f"Use at least {self.MIN_PASSPHRASE} characters. A short sentence works well."
        with self._lock:
            tokens = self._load()
            if any(t.get("email", "").lower() == email for t in tokens):
                return "This email cannot be registered here."
            base, n, uniq = name, 1, name
            while any(t["name"].lower() == uniq.lower() for t in tokens):
                n += 1
                uniq = f"{base} {n}"
            tokens.append({"name": uniq, "email": email, "role": role, "hash": _hash("unused:" + secrets.token_urlsafe(32)),
                           "read": list(read), "write": list(write), "max_visibility": max_visibility, "admin": False,
                           "ingest": False, "passphrase_hash": _pw_hash(passphrase.strip()),
                           "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            self._save(tokens)
        return err

    def set_role(self, name: str, role: str) -> str | None:
        if role not in ("admin", "user"):
            return "role must be admin or user"
        with self._lock:
            tokens = self._load()
            rec = next((t for t in tokens if t["name"] == name), None)
            if rec is None:
                return "No such person."
            if role == "user" and rec.get("role") == "admin" and \
                    sum(1 for t in tokens if t.get("role") == "admin" and t.get("passphrase_hash")) <= 1:
                return "There must be at least one admin."
            rec["role"] = role
            self._save(tokens)
        return None

    def admin_count(self) -> int:
        return sum(1 for t in self._load() if t.get("role") == "admin" and t.get("passphrase_hash"))

    def agent_principal(self, name: str) -> Principal | None:
        """What a connector approved by this person may do: the person's own read and write scopes, never admin or bulk ingest."""
        for t in self._load():
            if t["name"] == name:
                return Principal(name, tuple(t.get("read", ["**"])), tuple(t.get("write", [])),
                                 t.get("max_visibility", "internal"), False, False)
        return None

    def view_principal(self, name: str) -> Principal | None:
        """What a signed-in person sees in the browser: their own read scope, never write, ingest or admin."""
        for t in self._load():
            if t["name"] == name:
                return Principal(name, tuple(t.get("read", ["**"])), (), t.get("max_visibility", "internal"), False, False)
        return None

    def verify(self, token: str | None) -> Principal | None:
        if not token:
            return None
        h = _hash(token)
        found = None
        for t in self._load():  # compare all entries: no early exit on timing
            if hmac.compare_digest(t["hash"], h):
                found = t
        if not found:
            return None
        if found.get("operator"):
            # structurally incapable of anything but the ops endpoints, whatever else is stored on the record
            return Principal(found["name"], read=(), write=(), max_visibility="internal", admin=False,
                             ingest=False, operator=True)
        return Principal(found["name"], tuple(found.get("read", ["**"])), tuple(found.get("write", [])),
                         found.get("max_visibility", "internal"), bool(found.get("admin", False)),
                         bool(found.get("ingest", False)), exclusive=bool(found.get("exclusive", False)))


@dataclass
class FailureLimiter:
    """Block a client after repeated bad tokens. In-memory, per remote address."""
    max_failures: int = 10
    window: float = 60.0
    _hits: dict = field(default_factory=dict)

    def blocked(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        hits = [t for t in self._hits.get(key, []) if now - t < self.window]
        self._hits[key] = hits
        return len(hits) >= self.max_failures

    def fail(self, key: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self._hits.setdefault(key, []).append(now)

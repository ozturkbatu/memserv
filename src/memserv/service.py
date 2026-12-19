"""Core service object: one place that implements every operation. MCP, REST and CLI are thin layers over it."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from . import graph as g
from .auth import Principal, TokenStore

CONFIRM_PAGE = Principal("confirm-page")  # audit name for actions taken on the browser confirm page
SUPPORT_NAME = "Marketitive Support"
SUPPORT_EMAIL = "support@marketitive.com"
from .index import Index
from .policy import Policy, load_policy
from .confirm import MAX_WRONG_KEYS, ConfirmLinks
from .oauth import OAuth, OAuthError
from .people import Invites, SetupLinks, Sessions
from .write import WriteError, Writer

PROTOCOL_CANDIDATES = ("00 OS/02 Agent/Vault Protocol.md", "CLAUDE.md")


def _load_default_env() -> None:
    """So `memserv admin`/`serve`/etc. work from any shell, any directory, with no manual `source` step.
    Only fills in what the environment doesn't already set, so an explicit export or a systemd
    EnvironmentFile (a second instance on the same machine) always wins."""
    if os.environ.get("MEMSERV_VAULT"):
        return
    home = Path(os.environ.get("MEMSERV_HOME", "~/memserv-data")).expanduser()
    env_file = home / "memserv.env"
    if not env_file.is_file():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


class NotFound(Exception):
    pass


@dataclass
class Settings:
    vault: Path
    state: Path
    bind: str = "127.0.0.1"
    port: int = 47600
    allowed_hosts: tuple[str, ...] = ()
    frame_ancestors: tuple[str, ...] = ()  # origins allowed to embed the viewer (a kiosk page); empty = nobody
    public_url: str = ""  # base URL people open in a browser (confirm links); empty = http://bind:port

    @classmethod
    def from_env(cls) -> "Settings":
        _load_default_env()
        vault = Path(os.environ.get("MEMSERV_VAULT", "")).expanduser()
        state = Path(os.environ.get("MEMSERV_STATE", "~/.memserv")).expanduser()
        if not str(vault) or str(vault) == ".":
            raise SystemExit("MEMSERV_VAULT is not set")
        hosts = tuple(h for h in os.environ.get("MEMSERV_ALLOWED_HOSTS", "").split(",") if h)
        frames = tuple(o for o in os.environ.get("MEMSERV_FRAME_ANCESTORS", "").split() if o)
        return cls(vault=vault, state=state, bind=os.environ.get("MEMSERV_BIND", "127.0.0.1"),
                   port=int(os.environ.get("MEMSERV_PORT", "47600")), allowed_hosts=hosts, frame_ancestors=frames,
                   public_url=os.environ.get("MEMSERV_PUBLIC_URL", "").rstrip("/"))


class MemoryService:
    def __init__(self, settings: Settings):
        self.settings = settings
        settings.state.mkdir(parents=True, exist_ok=True)
        os.chmod(settings.state, 0o700)
        self.policy: Policy = load_policy(settings.state)
        self.index = Index(settings.vault, settings.state / "index.sqlite3", self.policy)
        self.tokens = TokenStore(settings.state / "tokens.json")
        self.writer = Writer(self.index, settings.state / "audit.jsonl")
        self.confirm_links = ConfirmLinks(settings.state / "confirm-links.json")
        self.setup_links = SetupLinks(settings.state / "setup-links.json")
        self.sessions = Sessions(settings.state / "sessions.json")
        self.oauth = OAuth(settings.state / "oauth.json")
        self.invites = Invites(settings.state / "invites.json")

    # ---- bootstrap ------------------------------------------------------
    def bootstrap(self, who: Principal) -> dict:
        self.index.sync_if_stale()
        protocol, source = "", None
        for cand in PROTOCOL_CANDIDATES:
            f = self.settings.vault / cand
            if f.is_file():
                protocol, source = f.read_text(encoding="utf-8"), cand
                break
        confirmed: dict[str, dict] = {}
        proposals = []
        for o in self.writer.ontologies():
            if not (who.can_read(o["path"]) and who.sees(o["visibility"])):
                continue
            if o["status"] == "confirmed" and o["business"] not in confirmed:
                text = (self.settings.vault / o["path"]).read_text(encoding="utf-8")
                confirmed[o["business"]] = {**o, "content": text[:30_000], "truncated": len(text) > 30_000}
            elif o["status"] == "proposed":
                proposals.append({k: o[k] for k in ("path", "business", "version")})
        onboarding = None
        if not confirmed and self.tokens.role_of(who.name) == "admin":
            f = Path(__file__).parent / "playbooks" / "chat-onboarding.md"
            onboarding = f.read_text(encoding="utf-8") if f.is_file() else None
        return {
            "protocol": protocol, "protocol_source": source,
            "onboarding": onboarding,
            "businesses": list(self.index.policy.extra_businesses),
            "ontologies": list(confirmed.values()),
            "ontology_proposals": proposals,
            "you_are": who.name,
            "permissions": {"read": list(who.read), "write": list(who.write),
                            "max_visibility": who.max_visibility, "admin": who.admin},
            "tools": ["search", "read", "list_notes", "write_note", "write_notes", "log_session", "feedback", "request_ontology_confirmation",
                      "backlinks", "neighbors", "graph_path", "stats"],
            "stats": self.index.stats(),
            "how_to": ("Search before you answer from memory. Cite note paths. Where an ontology is given, follow it: it was "
                       "confirmed by a human and says what the folders and kinds of notes mean. Propose changes as a new "
                       "ontology note (version + 1, status proposed); only a human confirms. Write decisions and state "
                       "through write_note or log_session; never store secrets or personal data."),
        }

    # ---- reading --------------------------------------------------------
    def search(self, who: Principal, query: str, **kw) -> dict:
        res = self.index.search(query, who, **kw)
        self.writer.audit(who, "search", None, "abstained" if res["abstained"] else "ok")
        return res

    def read(self, who: Principal, path: str, max_chars: int = 40_000) -> dict:
        self.index.sync_if_stale()
        row = self.index.get(path)
        if not self.index.visible(row, who):
            raise NotFound(path)
        text = (self.settings.vault / path).read_text(encoding="utf-8")
        bl = g.backlinks(self.index, who, path)
        return {"path": path, "uid": row["uid"], "title": row["title"], "visibility": row["visibility"],
                "sha": row["sha"], "content": text[:max_chars], "truncated": len(text) > max_chars,
                "backlinks": len(bl)}

    def list_notes(self, who: Principal, prefix: str = "", limit: int = 100, business: str | None = None,
                   type: str | None = None, status: str | None = None, include_retired: bool = False) -> list[dict]:
        self.index.sync_if_stale()
        with self.index.conn() as c:
            rows = c.execute("SELECT path,title,type,business,status,visibility,retired FROM notes WHERE path LIKE ? "
                             "ORDER BY path LIMIT ?", (prefix.replace("%", "") + "%", 2000)).fetchall()
        out = []
        for r in rows:
            if not (who.can_read(r["path"]) and who.sees(r["visibility"])):
                continue
            if business and r["business"] != business:
                continue
            if type and r["type"] != type:
                continue
            if status and r["status"] != status:
                continue
            if not include_retired and r["retired"]:
                continue
            out.append({k: r[k] for k in ("path", "title", "type", "business", "status", "visibility")})
        return out[:max(1, min(limit, 500))]

    # ---- graph ----------------------------------------------------------
    def graph(self, who, **kw): return g.graph(self.index, who, **kw)
    def backlinks(self, who, path, include_retired=False): return g.backlinks(self.index, who, path, include_retired)
    def neighbors(self, who, path, depth=1, include_retired=False): return g.neighbors(self.index, who, path, depth, include_retired)
    def graph_path(self, who, a, b, include_retired=False): return g.shortest_path(self.index, who, a, b, include_retired)

    # ---- writing --------------------------------------------------------
    def write_note(self, who, path, content, mode="create", expected_sha=None):
        return self.writer.write_note(who, path, content, mode, expected_sha)

    def log_session(self, who, harness, title, summary, business, client=None):
        return self.writer.log_session(who, harness, title, summary, business, client)

    # ---- self-update: local (memserv admin) and, scoped, from an operator token ------
    def check_update(self, who: Principal) -> dict:
        if not (who.admin or who.operator):
            raise WriteError("checking for updates requires an admin or operator token", 403)
        from . import updater
        return updater.check()

    def apply_update(self, who: Principal) -> dict:
        if not (who.admin or who.operator):
            raise WriteError("applying an update requires an admin or operator token", 403)
        from . import updater
        res = updater.apply()
        self.writer.audit(who, "apply_update", None, "ok" if res.get("updated") else "failed",
                          res.get("reason", ""))
        return res

    # ---- admin-only hard delete (human only, never agent-reachable) ------
    def retired_notes(self, who: Principal) -> list[dict]:
        self.index.sync_if_stale()
        return self.writer.retired_notes(who)

    def remove_note(self, who: Principal, path: str, by: str) -> dict:
        return self.writer.remove_note(who, path, by)

    def session_commits(self, who: Principal, path: str) -> dict:
        return self.writer.session_commits(path)

    def revert_session(self, who: Principal, path: str, by: str, skip_paths=None) -> dict:
        return self.writer.revert_session(who, path, by, skip_paths)

    # ---- ontology confirmation by a person, in a browser ------------------------------
    def request_confirmation(self, who: Principal, path: str) -> dict:
        """An agent asks for a link a person can open to confirm a proposed ontology."""
        self.index.sync_if_stale()
        row = self.index.get(path)
        if not self.index.visible(row, who):
            raise NotFound(path)
        o = next((x for x in self.writer.ontologies() if x["path"] == row["path"]), None)
        if o is None:
            raise WriteError("that note is not an ontology")
        if o["status"] != "proposed":
            raise WriteError(f"only a proposed ontology can be confirmed (this one is {o['status']})", 409)
        nonce, expires = self.confirm_links.create(row["path"], row["sha"], who.name)
        base = self.settings.public_url or f"http://{self.settings.bind}:{self.settings.port}"
        self.writer.audit(who, "request_confirmation", row["path"], "ok")
        return {"url": f"{base}/confirm/{nonce}", "expires_hours": 48,
                "tell_the_person": "Open this link in a browser and confirm with your own confirm key. "
                                   "Do not paste the confirm key into this chat."}

    def _live_link(self, nonce: str) -> dict:
        rec = self.confirm_links.get(nonce)
        if rec is None:
            raise WriteError("this link is not valid any more (used, expired or locked). Ask the agent for a new one.", 410)
        row = self.index.get(rec["path"])
        if row is None or row["sha"] != rec["sha"]:
            raise WriteError("the proposal changed after this link was made. Ask the agent for a new link.", 410)
        return rec

    # ---- people in a browser: setup link, passphrase, session ------------------------------------------
    def base_url(self) -> str:
        return self.settings.public_url or f"http://{self.settings.bind}:{self.settings.port}"

    def make_setup_link(self, name: str) -> str:
        """Operator only (CLI): a one-time link that lets the person choose their passphrase."""
        if not any(t["name"] == name for t in self.tokens.list()):
            raise WriteError(f"no such person or token: {name}", 404)
        return f"{self.base_url()}/setup/{self.setup_links.create(name)}"

    def setup_view(self, nonce: str) -> dict:
        rec = self.setup_links.get(nonce)
        if rec is None:
            raise WriteError("this link is not valid any more (used or expired). Ask for a new one.", 410)
        return {"name": rec["name"], "min_length": self.tokens.MIN_PASSPHRASE}

    def setup_commit(self, nonce: str, passphrase: str, confirm: str) -> str:
        rec = self.setup_links.get(nonce)
        if rec is None:
            raise WriteError("this link is not valid any more (used or expired). Ask for a new one.", 410)
        if passphrase.strip() != confirm.strip():
            raise WriteError("The two entries are not the same. Please type it again.", 400)
        err = self.tokens.set_passphrase(rec["name"], passphrase)
        if err:
            raise WriteError(err, 400)
        self.setup_links.use(nonce)
        self.writer.audit(CONFIRM_PAGE, "setup_passphrase", None, "ok", f"passphrase set for {rec['name']}")
        return rec["name"]

    # ---- connectors (ChatGPT, Claude.ai) sign in through OAuth ------------------------------------------
    def oauth_metadata(self) -> dict:
        b = self.base_url()
        return {"issuer": b, "authorization_endpoint": f"{b}/oauth/authorize", "token_endpoint": f"{b}/oauth/token",
                "registration_endpoint": f"{b}/oauth/register", "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"], "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"], "scopes_supported": ["memory"],
                "authorization_response_iss_parameter_supported": True}

    def resource_metadata(self) -> dict:
        b = self.base_url()
        return {"resource": f"{b}/mcp", "authorization_servers": [b], "bearer_methods_supported": ["header"],
                "scopes_supported": ["memory"]}

    def _oauth_params(self, q: dict) -> tuple[dict, dict]:
        """Validate an authorization request. Errors here are shown on our page; nothing is redirected to an unchecked address."""
        client = self.oauth.client(q.get("client_id", ""))
        if client is None:
            raise OAuthError("invalid_client", "This connector is not registered. Remove it and add it again.")
        if q.get("redirect_uri") not in client["redirect_uris"]:
            raise OAuthError("invalid_request", "The redirect address does not match the one registered.")
        if q.get("response_type") != "code" or q.get("code_challenge_method") != "S256" or len(q.get("code_challenge", "")) < 43:
            raise OAuthError("invalid_request", "The request does not use the secure sign-in method (PKCE S256).")
        res = q.get("resource") or ""
        if res and not res.startswith(self.base_url()):
            raise OAuthError("invalid_target", "The connector asked for a different service.")
        return client, q

    def oauth_request_view(self, q: dict) -> dict:
        client, _ = self._oauth_params(q)
        return {"client_name": client["name"]}

    def oauth_approve(self, q: dict, identifier: str, passphrase: str) -> str:
        client, q = self._oauth_params(q)
        name = self.tokens.verify_login(identifier, passphrase)
        if name is None:
            raise OAuthError("access_denied", "That email or passphrase was not recognised.", 401)
        if self.tokens.agent_principal(name) is None:
            raise OAuthError("access_denied", "No access is set up for this person.", 403)
        code = self.oauth.make_code(q["client_id"], q["redirect_uri"], q["code_challenge"], name, q.get("resource") or f"{self.base_url()}/mcp")
        self.writer.audit(CONFIRM_PAGE, "oauth_approve", None, "ok", f"{name} approved {client['name']}")
        from urllib.parse import urlencode
        params = {"code": code, "iss": self.base_url()}
        if q.get("state"):
            params["state"] = q["state"]
        sep = "&" if "?" in q["redirect_uri"] else "?"
        return q["redirect_uri"] + sep + urlencode(params)

    # ---- team invites ------------------------------------------------------------------------------------
    def role_scopes(self, role: str) -> tuple[tuple, tuple]:
        pol = self.index.policy
        return (("**",), ("**",)) if role == "admin" else (pol.role_user_read, pol.role_user_write)

    def make_invite(self, created_by: str, days: int = 7, max_uses: int = 25) -> tuple[str, str]:
        nonce, iid = self.invites.create(created_by, days, max_uses)
        self.writer.audit(CONFIRM_PAGE, "invite_create", None, "ok", f"{created_by}: invite {iid}")
        return f"{self.base_url()}/join/{nonce}", iid

    def join_view(self, nonce: str) -> dict:
        if self.invites.get(nonce) is None:
            raise WriteError("This invite is no longer valid (expired, full or ended). Ask your admin for a new one.", 410)
        return {"min_length": self.tokens.MIN_PASSPHRASE}

    def join_commit(self, nonce: str, name: str, email: str, passphrase: str, again: str) -> str:
        if self.invites.get(nonce) is None:
            raise WriteError("This invite is no longer valid (expired, full or ended). Ask your admin for a new one.", 410)
        if passphrase.strip() != again.strip():
            raise WriteError("The two passphrases are not the same. Please type it again.", 400)
        read, write = self.role_scopes("user")
        err = self.tokens.add_person(name, email, passphrase, "user", read, write)
        if err:
            raise WriteError(err, 400)
        person = self.tokens.find_person(email)["name"]
        self.invites.record_join(nonce, person, email.strip().lower())
        self.writer.audit(CONFIRM_PAGE, "join", None, "ok", f"{person} joined")
        return person

    def confirm_view(self, nonce: str) -> dict:
        self.index.sync_if_stale()
        rec = self._live_link(nonce)
        text = (self.settings.vault / rec["path"]).read_text(encoding="utf-8")
        o = next(x for x in self.writer.ontologies() if x["path"] == rec["path"])
        return {"path": rec["path"], "business": o["business"], "version": o["version"], "requested_by": rec["by"],
                "content": text[:60_000]}

    def confirm_commit(self, nonce: str, identifier: str, key: str) -> dict:
        self.index.sync_if_stale()
        rec = self._live_link(nonce)
        if not (key or "").strip() or not (identifier or "").strip() and not (key or "").startswith("cfk_"):
            raise WriteError("enter your email and passphrase first (nothing was submitted, no attempt used)", 400)
        person = self.tokens.confirmer(identifier, key)
        if person is None:
            n = self.confirm_links.wrong_key(nonce)
            self.writer.audit(CONFIRM_PAGE, "confirm_page", rec["path"], "wrong key")
            left = max(0, MAX_WRONG_KEYS - n)
            raise WriteError(f"that passphrase is not recognised ({left} attempts left before this link locks)", 403)
        if self.tokens.role_of(person) != "admin":
            self.writer.audit(CONFIRM_PAGE, "confirm_page", rec["path"], "refused: not an admin", person)
            raise WriteError("Only an admin can confirm the company structure. Ask an admin to confirm it.", 403)
        res = self.writer.confirm_ontology(rec["path"], person)
        self.confirm_links.use(nonce, person)
        self.writer.audit(CONFIRM_PAGE, "confirm_page", rec["path"], "ok", f"confirmed by {person}")
        return res

    def write_notes(self, who: Principal, items: list[dict]) -> dict:
        return self.writer.write_notes(who, items)

    def feedback(self, who: Principal, path: str, verdict: str, session: str | None = None) -> dict:
        row = self.index.get(path)
        if not self.index.visible(row, who):
            raise NotFound(path)
        self.index.add_feedback(path, verdict, who.name, session)
        self.writer.audit(who, "feedback", path, verdict)
        return {"path": path, "verdict": verdict}


__all__ = ["MemoryService", "Settings", "NotFound", "WriteError"]

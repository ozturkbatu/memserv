"""HTTP app: REST + OpenAPI, MCP at /mcp, SSE change feed. One auth middleware guards everything but /v1/health."""
from __future__ import annotations

import asyncio
import contextlib
import json
from contextvars import ContextVar

from fastapi import Depends, FastAPI, Query, Request
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import BaseModel
from starlette.responses import JSONResponse as StarletteJSON

from . import __version__
from .auth import FailureLimiter, Principal
from .oauth import OAuthError
from .service import MemoryService, NotFound, Settings
from .write import WriteError

_principal: ContextVar[Principal | None] = ContextVar("memserv_principal", default=None)

MCP_INSTRUCTIONS = (
    "Shared business memory for this team. At the start of every session call `bootstrap` once "
    "and follow the protocol it returns. Use `search` before answering from memory and cite note paths. "
    "Save decisions and project state with `write_note` or `log_session`. Never store credentials or personal data."
)


UI_DIR = Path(__file__).parent / "ui"
UI_FILES = {"company.html": "text/html; charset=utf-8", "setup.html": "text/html; charset=utf-8", "join.html": "text/html; charset=utf-8", "join.js": "text/javascript; charset=utf-8", "oauth.html": "text/html; charset=utf-8", "oauth.js": "text/javascript; charset=utf-8", "setup.js": "text/javascript; charset=utf-8", "company.js": "text/javascript; charset=utf-8", "confirm.html": "text/html; charset=utf-8", "confirm.js": "text/javascript; charset=utf-8",
            "index.html": "text/html; charset=utf-8", "app.js": "text/javascript; charset=utf-8",
            "vendor.js": "text/javascript; charset=utf-8", "md.js": "text/javascript; charset=utf-8", "style.css": "text/css; charset=utf-8"}
def ui_headers(settings: Settings) -> dict[str, str]:
    frames = " ".join(settings.frame_ancestors) or "'none'"
    return {
        "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                   f"connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors {frames}",
        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-cache",
    }


def current() -> Principal:
    who = _principal.get()
    if who is None:
        raise PermissionError("not authenticated")
    return who


class AuthMiddleware:
    OPEN = frozenset({"/v1/health"})
    # The confirm page is opened by a person in a browser. Its link is a one-time secret and confirming needs the
    # person's own confirm key, so it cannot use the agent's bearer token.
    OPEN_CONFIRM = ("/confirm/", "/v1/confirm/", "/setup/", "/v1/setup/", "/v1/login", "/v1/logout",
                    "/.well-known/", "/oauth/", "/v1/oauth/", "/join/", "/v1/join/")
    COOKIE = "memserv_session"
    OPEN_PREFIX = "/ui"  # static viewer files carry no data; every data call still needs a token

    def __init__(self, app, svc: MemoryService):
        self.app, self.svc, self.limiter = app, svc, FailureLimiter()
        self.confirm_limiter = FailureLimiter(max_failures=60, window=600.0)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(self.OPEN_CONFIRM):
            ip = (scope.get("client") or ("?",))[0]
            if self.confirm_limiter.blocked(ip):
                return await StarletteJSON({"error": "too many attempts"}, 429)(scope, receive, send)
            self.confirm_limiter.fail(ip)  # every call counts: a link page needs only two
            return await self.app(scope, receive, send)
        if scope["type"] != "http" or scope["path"] in self.OPEN or \
                scope["path"] == self.OPEN_PREFIX or scope["path"].startswith(self.OPEN_PREFIX + "/"):
            return await self.app(scope, receive, send)
        ip = (scope.get("client") or ("?",))[0]
        if self.limiter.blocked(ip):
            return await StarletteJSON({"error": "too many failed attempts"}, 429)(scope, receive, send)
        headers = dict(scope["headers"])
        auth = headers.get(b"authorization", b"").decode("latin-1")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else None
        who = self.svc.tokens.verify(token)
        if who is None and token and token.startswith("mat_"):           # a connector approved by a person
            name = self.svc.oauth.verify_access(token)
            who = self.svc.tokens.agent_principal(name) if name else None
        if who is None and token is None and scope["method"] == "GET" and scope["path"].startswith("/v1/"):
            # a person signed in through the browser: read-only, never writes, never the agent endpoint
            sid = _cookie(headers.get(b"cookie", b"").decode("latin-1"), self.COOKIE)
            name = self.svc.sessions.get(sid)
            who = self.svc.tokens.view_principal(name) if name else None
        if who is None:
            self.limiter.fail(ip)
            return await StarletteJSON({"error": "unauthorized"}, 401, headers={
                "WWW-Authenticate": f'Bearer resource_metadata="{self.svc.base_url()}/.well-known/oauth-protected-resource"'})(scope, receive, send)
        scope["principal"] = who
        reset = _principal.set(who)
        try:
            await self.app(scope, receive, send)
        finally:
            _principal.reset(reset)


# Harnesses use these hints to decide what needs approval: reads run freely, writes are additive and non-destructive.
def _cookie(header: str, name: str) -> str | None:
    for part in header.split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return v
    return None


READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
ADDITIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
WRITE_TOOLS = {"write_note", "write_notes", "log_session", "feedback", "request_ontology_confirmation"}


def build_mcp(svc: MemoryService) -> MCPServer:
    mcp = MCPServer("memory", instructions=MCP_INSTRUCTIONS)

    def guard(fn):
        try:
            return fn()
        except WriteError as e:
            raise ToolError(str(e)) from None
        except NotFound as e:
            raise ToolError(f"not found or not visible: {e}") from None

    @mcp.tool(annotations=READ_ONLY)
    def bootstrap() -> dict:
        """Call first in every session. Returns the vault protocol, your permissions and the tool list."""
        return svc.bootstrap(current())

    @mcp.tool(annotations=READ_ONLY)
    def search(query: str, limit: int = 8, business: str | None = None, type: str | None = None,
               include_retired: bool = False) -> dict:
        """Search memory with short keyword queries (names, project, topic), not full sentences. Returns ranked notes with snippets and missing_terms; abstained=true when nothing matches. confidence=low means some terms were dropped: verify before relying on it."""
        return svc.search(current(), query, limit=limit, business=business, type=type,
                          include_retired=include_retired)

    @mcp.tool(annotations=READ_ONLY)
    def read(path: str, max_chars: int = 40000) -> dict:
        """Read one note by vault-relative path. Returns content and sha (needed to replace it)."""
        return guard(lambda: svc.read(current(), path, max_chars))

    @mcp.tool(annotations=READ_ONLY)
    def list_notes(prefix: str = "", limit: int = 100, business: str | None = None, type: str | None = None,
                   status: str | None = None, include_retired: bool = False) -> list[dict]:
        """List notes whose path starts with prefix. Archived/superseded notes are excluded unless include_retired is set."""
        return svc.list_notes(current(), prefix, limit, business=business, type=type, status=status,
                              include_retired=include_retired)

    @mcp.tool(annotations=ADDITIVE)
    def write_note(path: str, content: str, mode: str = "create", expected_sha: str | None = None) -> dict:
        """Create, append to or replace a note. New notes need frontmatter: business, type, status, date.
        mode=replace requires expected_sha from read. Secrets are refused."""
        return guard(lambda: svc.write_note(current(), path, content, mode, expected_sha))

    @mcp.tool(annotations=ADDITIVE)
    def write_notes(notes: list[dict]) -> dict:
        """Create several notes in one call (up to 50). Each item: {path, content, mode?, expected_sha?}, the same rules as write_note.
        Each note is checked on its own: the result lists which were written and which were refused, with the reason."""
        return guard(lambda: svc.write_notes(current(), notes))

    @mcp.tool(annotations=ADDITIVE)
    def request_ontology_confirmation(path: str) -> dict:
        """Get a one-time link for a proposed ontology note. Give the link to the person; they open it in a browser and confirm with their own confirm key. You cannot confirm it yourself, and must never ask for or handle the key."""
        return guard(lambda: svc.request_confirmation(current(), path))

    @mcp.tool(annotations=ADDITIVE)
    def log_session(harness: str, title: str, summary: str, business: str, client: str | None = None) -> dict:
        """Record a session digest under 00 OS/04 Sessions. harness is e.g. codex, claude-code, hermes."""
        return guard(lambda: svc.log_session(current(), harness, title, summary, business, client))

    @mcp.tool(annotations=ADDITIVE)
    def feedback(path: str, verdict: str, session: str | None = None) -> dict:
        """Mark a note ok, wrong or stale after using it."""
        return guard(lambda: svc.feedback(current(), path, verdict, session))

    @mcp.tool(annotations=READ_ONLY)
    def backlinks(path: str, include_retired: bool = False) -> list[dict]:
        """Notes that link to this note."""
        return svc.backlinks(current(), path, include_retired)

    @mcp.tool(annotations=READ_ONLY)
    def neighbors(path: str, depth: int = 1, include_retired: bool = False) -> dict:
        """Linked notes around a note, up to depth hops. Returns nodes and typed edges."""
        return svc.neighbors(current(), path, depth, include_retired)

    @mcp.tool(annotations=READ_ONLY)
    def graph_path(a: str, b: str, include_retired: bool = False) -> dict:
        """Shortest link path between two notes."""
        return svc.graph_path(current(), a, b, include_retired)

    @mcp.tool(annotations=READ_ONLY)
    def stats() -> dict:
        """Index size and link counts."""
        return svc.index.stats()

    return mcp


class NoteIn(BaseModel):
    path: str
    content: str
    mode: str = "create"
    expected_sha: str | None = None


class IngestItem(BaseModel):
    path: str
    content: str


class IngestBatch(BaseModel):
    upserts: list[IngestItem] = []
    deletes: list[str] = []


class ConfirmRequest(BaseModel):
    path: str


class ConfirmCommit(BaseModel):
    key: str
    email: str = ""


class JoinCommit(BaseModel):
    name: str
    email: str
    passphrase: str
    again: str


class SetupCommit(BaseModel):
    passphrase: str
    again: str


class Login(BaseModel):
    passphrase: str
    email: str = ""


class SessionIn(BaseModel):
    harness: str
    title: str
    summary: str
    business: str
    client: str | None = None


class FeedbackIn(BaseModel):
    path: str
    verdict: str
    session: str | None = None


def create_app(svc: MemoryService, settings: Settings) -> FastAPI:
    mcp = build_mcp(svc)
    hosts = [f"{settings.bind}:{settings.port}", "127.0.0.1:*", "localhost:*", *settings.allowed_hosts]
    mcp_app = mcp.streamable_http_app(
        stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                                     allowed_hosts=hosts, allowed_origins=[]),
    )

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with mcp_app.router.lifespan_context(mcp_app):
            await asyncio.to_thread(svc.index.sync, True)
            yield

    app = FastAPI(title="memserv", version=__version__, lifespan=lifespan)

    def who(request: Request) -> Principal:
        return request.scope["principal"]

    @app.exception_handler(WriteError)
    async def _we(_r, e: WriteError):
        return JSONResponse({"error": str(e)}, status_code=e.code)

    @app.exception_handler(NotFound)
    async def _nf(_r, e: NotFound):
        return JSONResponse({"error": f"not found or not visible: {e}"}, status_code=404)

    @app.get("/v1/health")
    def health():
        return {"ok": True, "version": __version__}

    @app.get("/v1/bootstrap")
    def bootstrap(p: Principal = Depends(who)):
        return svc.bootstrap(p)

    @app.get("/v1/search")
    def search(q: str, limit: int = 8, business: str | None = None, type: str | None = None,
               include_retired: bool = False, p: Principal = Depends(who)):
        return svc.search(p, q, limit=limit, business=business, type=type, include_retired=include_retired)

    @app.get("/v1/notes")
    def list_notes(prefix: str = "", limit: int = 100, business: str | None = None, type: str | None = None,
                   status: str | None = None, include_retired: bool = False, p: Principal = Depends(who)):
        return svc.list_notes(p, prefix, limit, business=business, type=type, status=status,
                              include_retired=include_retired)

    @app.get("/v1/notes/{path:path}")
    def read_note(path: str, max_chars: int = 40000, p: Principal = Depends(who)):
        return svc.read(p, path, max_chars)

    @app.post("/v1/notes")
    def write_note(body: NoteIn, p: Principal = Depends(who)):
        return svc.write_note(p, body.path, body.content, body.mode, body.expected_sha)

    @app.get("/v1/ingest/state")
    def ingest_state(prefix: str = "", p: Principal = Depends(who)):
        return svc.writer.ingest_state(p, prefix)

    @app.post("/v1/ingest/batch")
    def ingest_batch(body: IngestBatch, p: Principal = Depends(who)):
        return svc.writer.ingest_batch(p, [u.model_dump() for u in body.upserts], body.deletes)

    @app.post("/v1/ontology/confirm-request")
    def confirm_request(body: ConfirmRequest, p: Principal = Depends(who)):
        return svc.request_confirmation(p, body.path)

    @app.get("/v1/confirm/{nonce}")
    def confirm_view(nonce: str):
        return svc.confirm_view(nonce)

    def sign_in(resp: JSONResponse, name: str) -> JSONResponse:
        secure = "; Secure" if svc.settings.public_url.startswith("https://") else ""
        resp.headers["Set-Cookie"] = (f"{AuthMiddleware.COOKIE}={svc.sessions.create(name)}; Path=/; HttpOnly; "
                                      f"SameSite=Strict; Max-Age=43200{secure}")
        return resp

    @app.post("/v1/confirm/{nonce}")
    def confirm_commit(nonce: str, body: ConfirmCommit):
        res = svc.confirm_commit(nonce, body.email, body.key)
        return sign_in(JSONResponse(res), res["confirmed_by"])   # they just proved who they are: the map opens straight away

    @app.get("/setup/{nonce}")
    def setup_page(nonce: str):
        return FileResponse(UI_DIR / "setup.html", media_type="text/html; charset=utf-8", headers=ui_headers(settings))

    @app.get("/v1/setup/{nonce}")
    def setup_view(nonce: str):
        return svc.setup_view(nonce)

    @app.post("/v1/setup/{nonce}")
    def setup_commit(nonce: str, body: SetupCommit):
        name = svc.setup_commit(nonce, body.passphrase, body.again)
        return sign_in(JSONResponse({"ok": True, "name": name}), name)

    @app.post("/v1/login")
    def login(body: Login, request: Request):
        ip = (request.client.host if request.client else "?")
        if app.state.login_limiter.blocked(ip):
            return JSONResponse({"error": "Too many wrong attempts. Please wait ten minutes and try again."}, 429)
        acct = (body.email or "").strip().lower()
        if acct and app.state.account_limiter.blocked(acct):
            return JSONResponse({"error": "Too many wrong attempts for this account. Please wait ten minutes."}, 429)
        name = svc.tokens.verify_login(body.email, body.passphrase)
        if name is None:
            app.state.login_limiter.fail(ip)
            if acct:
                app.state.account_limiter.fail(acct)
            return JSONResponse({"error": "That email or passphrase was not recognised."}, 401)
        return sign_in(JSONResponse({"ok": True, "name": name}), name)

    # ---- OAuth for connectors -------------------------------------------------------------------------
    def oerr(e: OAuthError) -> JSONResponse:
        return JSONResponse({"error": e.error, "error_description": e.description}, e.status,
                            headers={"Cache-Control": "no-store"})

    @app.get("/.well-known/oauth-authorization-server")
    @app.get("/.well-known/oauth-authorization-server/{rest:path}")
    def oauth_meta(rest: str = ""):
        return svc.oauth_metadata()

    @app.get("/.well-known/oauth-protected-resource")
    @app.get("/.well-known/oauth-protected-resource/{rest:path}")
    def resource_meta(rest: str = ""):
        return svc.resource_metadata()

    @app.post("/oauth/register")
    async def oauth_register(request: Request):
        try:
            body = await request.json()
            res = svc.oauth.register(body.get("redirect_uris"), body.get("client_name", ""))
        except OAuthError as e:
            return oerr(e)
        except Exception:
            return oerr(OAuthError("invalid_client_metadata", "send a JSON body with redirect_uris"))
        return JSONResponse({"client_id": res["client_id"], "client_name": res["name"], "redirect_uris": res["redirect_uris"],
                             "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
                             "response_types": ["code"]}, 201, headers={"Cache-Control": "no-store"})

    @app.get("/oauth/authorize")
    def oauth_page():
        return FileResponse(UI_DIR / "oauth.html", media_type="text/html; charset=utf-8", headers=ui_headers(settings))

    @app.get("/v1/oauth/request")
    def oauth_request(request: Request):
        try:
            return svc.oauth_request_view(dict(request.query_params))
        except OAuthError as e:
            return oerr(e)

    @app.post("/v1/oauth/approve")
    async def oauth_approve(request: Request):
        ip = (request.client.host if request.client else "?")
        if app.state.login_limiter.blocked(ip):
            return JSONResponse({"error": "too_many_attempts", "error_description": "Too many wrong attempts. Please wait ten minutes."}, 429)
        body = await request.json()
        try:
            acct = str(body.get("email", "")).strip().lower()
            if acct and app.state.account_limiter.blocked(acct):
                return JSONResponse({"error": "too_many_attempts", "error_description": "Too many wrong attempts for this account. Please wait ten minutes."}, 429)
            url = svc.oauth_approve({k: str(v) for k, v in body.items() if k not in ("passphrase", "email")},
                                    str(body.get("email", "")), str(body.get("passphrase", "")))
        except OAuthError as e:
            if e.error == "access_denied" and e.status == 401:
                app.state.login_limiter.fail(ip)
                if acct:
                    app.state.account_limiter.fail(acct)
            return oerr(e)
        return {"redirect": url}

    @app.post("/oauth/token")
    async def oauth_token(request: Request):
        from urllib.parse import parse_qs
        f = {k: v[0] for k, v in parse_qs((await request.body()).decode("utf-8", "ignore")).items()}
        try:
            if svc.oauth.client(f.get("client_id", "")) is None:
                raise OAuthError("invalid_client", "unknown client", 401)
            if f.get("grant_type") == "authorization_code":
                out = svc.oauth.exchange_code(f.get("code", ""), f["client_id"], f.get("redirect_uri", ""), f.get("code_verifier", ""))
            elif f.get("grant_type") == "refresh_token":
                out = svc.oauth.refresh(f.get("refresh_token", ""), f["client_id"])
            else:
                raise OAuthError("unsupported_grant_type", "use authorization_code or refresh_token")
        except OAuthError as e:
            return oerr(e)
        return JSONResponse(out, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

    @app.get("/join/{nonce}")
    def join_page(nonce: str):
        return FileResponse(UI_DIR / "join.html", media_type="text/html; charset=utf-8", headers=ui_headers(settings))

    @app.get("/v1/join/{nonce}")
    def join_view(nonce: str):
        return svc.join_view(nonce)

    @app.post("/v1/join/{nonce}")
    def join_commit(nonce: str, body: JoinCommit, request: Request):
        ip = (request.client.host if request.client else "?")
        if app.state.join_limiter.blocked(ip):
            return JSONResponse({"error": "Too many attempts. Please wait ten minutes."}, 429)
        app.state.join_limiter.fail(ip)   # every attempt counts
        name = svc.join_commit(nonce, body.name, body.email, body.passphrase, body.again)
        return sign_in(JSONResponse({"ok": True, "name": name}), name)

    @app.post("/v1/logout")
    def logout(request: Request):
        svc.sessions.delete(request.cookies.get(AuthMiddleware.COOKIE))
        resp = JSONResponse({"ok": True})
        resp.headers["Set-Cookie"] = f"{AuthMiddleware.COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
        return resp

    @app.get("/v1/me")
    def me(p: Principal = Depends(who)):
        return {"name": p.name}

    @app.get("/confirm/{nonce}")
    def confirm_page(nonce: str):
        return FileResponse(UI_DIR / "confirm.html", media_type="text/html; charset=utf-8", headers=ui_headers(settings))

    @app.post("/v1/sessions")
    def log_session(body: SessionIn, p: Principal = Depends(who)):
        return svc.log_session(p, body.harness, body.title, body.summary, body.business, body.client)

    @app.post("/v1/feedback")
    def feedback(body: FeedbackIn, p: Principal = Depends(who)):
        return svc.feedback(p, body.path, body.verdict, body.session)

    @app.get("/v1/graph")
    def graph(business: str | None = None, type: str | None = None, status: str | None = None,
              include_retired: bool = True, center: str | None = None, depth: int = Query(2, ge=0, le=6),
              max_nodes: int = Query(5000, ge=1, le=20000), p: Principal = Depends(who)):
        return svc.graph(p, business=business, type=type, status=status, include_retired=include_retired,
                         center=center, depth=depth, max_nodes=max_nodes)

    @app.get("/v1/backlinks")
    def backlinks(path: str, include_retired: bool = False, p: Principal = Depends(who)):
        return svc.backlinks(p, path, include_retired)

    @app.get("/v1/neighbors")
    def neighbors(path: str, depth: int = Query(1, ge=1, le=4), include_retired: bool = False, p: Principal = Depends(who)):
        return svc.neighbors(p, path, depth, include_retired)

    @app.get("/v1/graph/path")
    def graph_path(a: str, b: str, include_retired: bool = False, p: Principal = Depends(who)):
        return svc.graph_path(p, a, b, include_retired)

    @app.get("/v1/stats")
    def stats(p: Principal = Depends(who)):
        return svc.index.stats()

    # ---- ops: update check/apply. Admin (locally, in memserv admin) or a narrowly-scoped operator token
    # (a future remote operator panel, with no SSH access to this host). Not an MCP tool: never agent-reachable. ----
    @app.post("/v1/ops/check-update")
    def ops_check_update(p: Principal = Depends(who)):
        return svc.check_update(p)

    @app.post("/v1/ops/apply-update")
    def ops_apply_update(p: Principal = Depends(who)):
        return svc.apply_update(p)

    @app.get("/v1/changes")
    async def changes(request: Request, p: Principal = Depends(who)):
        async def stream():
            last = -1
            while not await request.is_disconnected():
                await asyncio.to_thread(svc.index.sync_if_stale, 1.0)
                if svc.index.version != last:
                    last = svc.index.version
                    yield f"event: change\ndata: {json.dumps({'version': last})}\n\n"
                else:
                    yield ": keepalive\n\n"
                await asyncio.sleep(2)
        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get("/ui")
    @app.get("/ui/")
    @app.get("/ui/{name}")
    def ui(name: str = "index.html"):
        if name not in UI_FILES:  # fixed allowlist: no path traversal, no directory listing
            raise HTTPException(404, "not found")
        return FileResponse(UI_DIR / name, media_type=UI_FILES[name], headers=ui_headers(settings))

    app.mount("/", mcp_app)
    app.state.login_limiter = FailureLimiter(max_failures=10, window=600.0)   # wrong passphrases, per address
    app.state.account_limiter = FailureLimiter(max_failures=10, window=600.0) # wrong passphrases, per account
    app.state.join_limiter = FailureLimiter(max_failures=20, window=600.0)    # join attempts, per address
    return AuthMiddleware(app, svc)  # type: ignore[return-value]

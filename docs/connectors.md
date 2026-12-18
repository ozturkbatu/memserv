# Connecting ChatGPT and Claude.ai (remote MCP)

Status: the OAuth server is built and tested locally (version 0.5.0). It is **not exposed to the internet yet**; that
needs a public HTTPS address and a decision per client instance (see "Going public").

## What a connector needs (checked against the vendors' docs, 2026-12-18)
- A public **HTTPS** MCP endpoint (`https://<host>/mcp`). Neither service can reach a Tailscale-only address.
- OAuth 2.1: protected-resource metadata (RFC 9728), authorization-server metadata (RFC 8414), **PKCE S256**, dynamic client
  registration (RFC 7591), and for ChatGPT's fixed redirect an `iss` parameter on the authorization response.
- Redirect addresses: Claude.ai `https://claude.ai/api/mcp/auth_callback`; ChatGPT
  `https://chatgpt.com/connector_platform_oauth_redirect` (or `https://chatgpt.com/connector/oauth/<id>`).

## What memserv does
- `/.well-known/oauth-protected-resource` and `/.well-known/oauth-authorization-server` describe the sign-in.
  A request to `/mcp` without a token answers 401 with a `WWW-Authenticate: Bearer resource_metadata=...` header.
- `POST /oauth/register` registers a connector, **only** for the known connector redirect addresses (and loopback addresses
  for local clients such as Claude Code). Anything else is refused.
- `/oauth/authorize` is a page where the person enters their **email and passphrase** to allow the connector. Wrong passphrases share
  the sign-in lockout (ten per address per ten minutes).
- `POST /oauth/token` swaps the single-use code (5 minutes, bound to client and redirect address, PKCE checked) for an
  access token (1 hour) and a rotating refresh token (30 days). A refresh token that is used twice revokes the whole grant.
- A connector acts as **the person who approved it**, with that person's own read and write scopes. Never admin, never bulk
  ingest. If the person's token is removed, their connectors stop working at once.
- `memserv token connectors` lists approvals; `memserv token revoke-connectors NAME` ends all of a person's connections.
- ChatGPT and Claude ask for approval before write actions; that is their own control and stays on.

## Going public (per client instance, needs a decision each time)
1. Choose the address, for example `<client>.<your domain>`, and route it through a Cloudflare Tunnel to the instance's port.
   Publish only what connectors and people need: `/mcp`, `/.well-known/*`, `/oauth/*`, `/v1/oauth/*`, `/setup/*`, `/join/*`, `/v1/join/*`,
   `/confirm/*`, `/v1/confirm/*`, `/v1/login`, `/v1/logout`, `/ui/*`, and `/v1/*` for the company map. Keep bulk ingest private.
2. In `/etc/memserv/<name>.env` set `MEMSERV_PUBLIC_URL=https://<host>` and add `<host>` to `MEMSERV_ALLOWED_HOSTS`;
   restart the instance.
3. In ChatGPT (Settings, Connectors, add custom connector) or Claude.ai (Settings, Connectors, add custom connector), enter
   `https://<host>/mcp`. The person signs in with their email and passphrase on the memserv page and allows it. An admin can pre-install the connector for the whole workspace; every person still approves it with their own sign-in and gets only their own rights.
4. Test with a fictional business first. Real client data goes public only after the client agreed.

## Known limits
- ChatGPT and Claude.ai connector flows have open reports of failures after the code is issued; test with the real
  services before promising a client anything.
- Whether the ChatGPT and Claude desktop apps expose connectors the same way as the web is not verified.
- Agents on those services can search and save notes, but cannot read a client's local drive; the first import stays with the
  operator or a local agent.

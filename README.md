# memserv

Harness-agnostic memory over a Markdown store. One service, three front doors (MCP, REST/OpenAPI, CLI), one set of rules.
Any harness (Claude Code, Codex, Hermes, a future one) connects to it like a tool instead of reading a vault folder.

Vault project note: `98 Administrative/01 Projects/Memory Service.md`.

## What it does

| Tool | Purpose |
|---|---|
| `bootstrap` | Returns the vault protocol (`00 OS/02 Agent/Vault Protocol.md`), the caller's permissions and the tool list. Called first in every session. |
| `search` | SQLite FTS5 + BM25. Short keyword queries. Abstains when nothing matches; `confidence: low` when terms were dropped. |
| `read`, `list_notes` | Read by path. `read` returns the `sha` needed to replace a note. |
| `write_note` | `create` / `append` / `replace` (needs `expected_sha`). Validates frontmatter, refuses secrets, enforces per-token path scopes, commits to a local git repo. |
| `log_session` | Writes a session digest to `00 OS/04 Sessions/`. |
| `feedback` | `ok` / `wrong` / `stale` counters per note. |
| `backlinks`, `neighbors`, `graph_path` | Link graph from wikilinks and frontmatter relations. |

REST mirrors these under `/v1/*` (`/openapi.json`), plus `GET /v1/graph` (nodes and typed edges for a viewer) and
`GET /v1/changes` (SSE change feed). MCP is served at `/mcp` (streamable HTTP, stateless).

## Layout

```
src/memserv/
  notes.py     frontmatter, wikilinks, text folding (Turkish/German)
  policy.py    visibility defaults, ranking factors, protected paths, globs
  index.py     SQLite index, incremental sync, search, feedback
  graph.py     graph, backlinks, neighbors, shortest path
  write.py     guarded writes, secret scan, atomic replace, git commit, audit
  auth.py      per-client tokens (SHA-256 only), scopes, failure limiter
  service.py   one implementation of every operation
  server.py    FastAPI + MCP + auth middleware
  cli.py       serve | index | search | doctor | token
```

## Configuration

Environment: `MEMSERV_VAULT` (store), `MEMSERV_STATE` (index, tokens, audit log), `MEMSERV_BIND`, `MEMSERV_PORT`,
`MEMSERV_ALLOWED_HOSTS` (host:port values accepted in the `Host` header). Optional `policy.toml` in the state dir.

```
memserv token create hermes --read '**' --write '00 OS/08 Agent Output/**'
memserv token create admin --read '**' --write '**' --max-visibility private --admin
memserv serve
```

A token is printed once; only its hash is stored. `--admin` is required to write protected paths
(`CLAUDE.md`, `AGENTS.md`, `00 OS/02 Agent/**`, `00 OS/06 Scripts/**`).

## Production layout (one host, several instances)

One install, one instance per business. Files in `deploy/`:

| Piece | Path on the host |
|---|---|
| Code (venv) | `/opt/memserv/venv` |
| Instance settings | `/etc/memserv/NAME.env` (store, state, bind, port, allowed hosts) |
| Instance state (index, tokens, audit log, `policy.toml`) | `/var/lib/memserv/NAME/` |
| Store (Markdown + git) | per instance; client instances use `/srv/memserv/NAME/store` |
| Service | `memserv@NAME.service`, snapshots every 30 min by `memserv-snapshot@NAME.timer` |
| Run as | the `memserv` user (client instances); the existing `vault` instance runs as root because its store is under `/root` |

```
deploy/new-instance.sh NAME PORT [--allow-host HOST:PORT]   # creates user, dirs, env, units, admin token (written to /root/memserv-NAME-admin-token, never printed)
memserv-ctl NAME token create agent --read '**' --write 'Ontology/**'   # admin commands for one instance
memserv-ctl NAME ontology confirm "Ontology/Ontology - x v1.md" --by "Name"
```

Per client: one store, tokens per person and per agent (the token name is the author recorded on notes), `businesses = ["name"]` in the instance's `policy.toml`, ingest with `memserv ingest SOURCE --dest STORE --prefix P`, review queue worked by the agent, ontology proposed by the agent and confirmed by a human.

## Onboarding a client (agent-driven)

The agent is the bridge to the client's drive; memserv never holds drive credentials, and sensitive files never leave the
client's machine. Playbook the agent follows: `docs/onboarding-agent.md`.

```
memserv ingest DRIVE --dest STAGING --prefix Name --exclude Privat --exclude 'HR/*'   # convert + gate locally; exclusions are remembered
memserv review list|decide ...                                                          # the person answers; the agent records it
memserv push STAGING --prefix Name --server URL --token-file F                          # uploads only approved, changed notes; removes notes of deleted files
```

- `push` needs a token with the `ingest` permission (`memserv token create NAME --ingest ...`). The server refuses to
  overwrite notes a person or agent wrote, refuses secrets, and respects the token's write scope.
- An **admin** confirms the ontology in a browser: the agent calls `request_ontology_confirmation` and hands over a one-time
  link (bound to the exact proposal); the admin enters their email and personal passphrase. Only admins can confirm. Five
  wrong entries lock the link.
- **People.** Two roles: `admin` (confirms structure, invites, removes) and `user` (reads, writes to a shared area set in
  `policy.toml` under `[roles.user]`). Everyone signs in with email and passphrase (12+ characters, stored only as a salted
  scrypt hash). The passphrase opens the company map and approves the ChatGPT or Claude connector; the browser session is
  read-only and never reaches the agent endpoint. Ten wrong passphrases per address or per account lock sign-in for ten
  minutes. Admins create **team invite links** in `memserv admin`: a link expires (7 days by default), has a use limit and can
  be ended. A colleague opens it, enters name, email and passphrase, and is in; nobody else can join. A forgotten passphrase
  is reset by another admin in `memserv admin` (People → Reset passphrase) or with `memserv admin --reset-passphrase EMAIL`;
  this ends that person's signed-in browser sessions and connected assistants, since those were approved with the old
  passphrase.
- `MEMSERV_PUBLIC_URL` sets the base of those links when the server is reached under another address.
- Locked out entirely (every admin forgot their passphrase)? See `docs/support.md`: `memserv rescue --email ...` creates or
  resets one ordinary admin account, but only from a shell on the machine the instance runs on.
- Every command (`admin`, `serve`, `backup`, `rescue`, ...) finds `~/memserv-data` on its own, from any directory, with
  no manual `source memserv.env` step. A second instance on the same machine: set `MEMSERV_HOME` to its data folder, or
  export `MEMSERV_VAULT`/`MEMSERV_STATE` yourself (either always wins over the default).
- `memserv admin` opens as a full terminal UI in a real terminal: a people table, invite links, connected assistants and
  status, navigated with the mouse, arrow keys or the number keys shown. `memserv admin --plain` gives the older
  type-an-answer version instead (also used automatically over a script or a plain pipe); `--reset-passphrase EMAIL`
  stays non-interactive either way.

## Set it up for a company (self-hosting)

You need: an always-on computer (a small VPS, or a Mac mini or workstation at the office), a domain on Cloudflare, and an
admin or owner account at ChatGPT Business/Enterprise or Claude Team/Enterprise (to add a custom connector for everyone).

```
uv tool install memserv        # or: pipx install memserv
memserv init                   # company name, public address, Cloudflare tunnel token, first admin
memserv admin                  # people, invite links, connected assistants
memserv backup --to ~/memserv-backups   # run daily (cron or launchd); copy the folder offsite
```

`memserv init` writes the settings, creates the store, asks for the first admin's name, email and passphrase, and, only after
you answer yes, hands your Cloudflare tunnel token to `cloudflared` so the public address works. It then offers, also
opt-in, a Marketitive support account for if you ever want help — see `docs/support.md`. Create the tunnel first in
Cloudflare (Zero Trust, Networks, Tunnels), add a public hostname such as `memory.yourcompany.com` pointing to
`http://localhost:47600`, and copy its token. Then add the connector `https://<hostname>/mcp` in ChatGPT or Claude, ask the
assistant to set up the company memory, and confirm the structure in the browser. See `docs/connectors.md`.

Backups: `memserv backup` writes a dated archive (store with its git history, settings, no search index) and keeps the
newest 14. The archive contains password hashes: store it on an encrypted disk or in an encrypted repository such as restic.
To restore, unpack it, put `store` and `state` where `MEMSERV_VAULT` and `MEMSERV_STATE` point, and start the service; the
index rebuilds itself.

## Security model

- Binds to the Tailscale address only. No public hostname, no Cloudflare.
- Every route except `/v1/health` needs a bearer token. Ten bad tokens in a minute lock that address out for the window.
- MCP DNS-rebinding protection with an explicit host allow-list.
- Visibility (`public` < `internal` < `private`) and read/write path scopes apply to search, read, graph and the UI alike.
- Writes: path normalisation, no hidden files, no symlink escape, size cap, secret refusal (the value is never echoed or logged),
  optimistic concurrency, file lock. The audit log records client, tool, path and outcome, never content.
- systemd sandbox: `ProtectSystem=strict`, only the state directory writable (read-only instance), `MemoryMax=512M`.

## Tests

```
uv run pytest                                   # unit + live-server + MCP client tests
MEMSERV_REAL_VAULT=/path/to/md-copy uv run pytest tests/test_realvault.py   # golden questions on real notes
```

## Known limits

- Keyword search, not semantic. Questions phrased as full sentences can miss notes that use different words.
- Archived and superseded notes are excluded unless `include_retired` is set.
- Node IDs are `p-<hash of path>` unless a note has a `uid:` in its frontmatter, so a rename changes the ID of a note without one.
- Turkish handling is character folding only; no stemming.

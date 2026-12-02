# WS Team — Stack Decision

Recorded 2026-12-02 (see [ADR-0001](../decisions/0001-architecture-and-stack.md)).

## Chosen Stack

| Area | Choice | Evidence & Rationale |
|---|---|---|
| Backend & Orchestrator | Python 3.12+ (`uv`), FastAPI, Uvicorn | `[S]` Native `asyncio.create_subprocess_exec` for non-blocking CLI orchestration, single-port static + API + SSE serving. |
| Persistence | SQLite 3 (WAL mode, foreign keys on) | `[S]` Zero-daemon ACID store for messages, participants, native session bindings, runs, tasks, atomic checkout leases, and peer reviews. Fits single-owner local and small self-hosted scale cleanly. |
| Realtime Push | Server-Sent Events (SSE) | `[S]` Native browser `EventSource`, automatic reconnect, ideal for unidirectional live updates to `Messages`, read-only `Observer`, and `Activity` without WebSocket state complexity. |
| Agent Integration | Pluggable `AgentAdapter` (`claude -p --resume`, `agy -p --resume`) | `[S]` Preserves native subscriptions, skills, rules, and hooks, streams structured NDJSON with session IDs, and exits non-zero on invalid resume IDs (zero silent fallback). |
| Agent-to-Platform Bridge | Stdio MCP server (`ws-team mcp`) + scoped HTTP/CLI helper | `[S]` Matches Claude Code (`--mcp-config`) and Antigravity (`mcpServers`) native tool ecosystems; scoped per-run tokens authenticate every agent action. |
| Frontend | React 19, TypeScript, Vite | `[S]` Fast dev/build loop (`Node 20+`), clean component structure for the 3-view UI (`Messages`, `Observer`, `Activity`). |
| Design Language | Maano Instrument (`frontend/src/styles/tokens.css`) | `[S]` Near-black default (`#0A0B0C`), light toggle, self-hosted Maano Grotesk + IBM Plex Mono fonts, single `#F0502F` accent. |
| Hosting | Local Linux / WSL2 / macOS host process | `[S]` Host process has direct access to native `claude`/`agy` CLIs, `~/.claude/projects`, `~/.gemini/antigravity-cli`, and local Git worktrees. |

## Revisit Triggers

- Multi-user authentication / remote team members beyond the workspace owner → add OIDC/Passkey auth and evaluate PostgreSQL.
- Native mobile push notifications become mandatory → add ntfy/Web Push or an optional Matrix bridge without replacing core SQLite storage.
- `claude` or `agy` deprecate `-p --resume` in favor of ACP → add an `AcpAgentAdapter` implementing `AgentAdapter`.

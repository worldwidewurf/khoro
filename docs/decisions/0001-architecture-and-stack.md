# ADR-0001: Self-Hosted Messaging Backbone, Native CLI Adapters, and UI Stack

- **Status:** Accepted (2026-12-02)
- **Deciders:** Workspace owner
- **Context:** Khoro (`ws-team`) is a self-hosted collaboration platform where humans and AI coding agents (initially Claude Code and Google Antigravity) communicate asynchronously, resume existing native coding sessions, collaborate safely on shared Git repositories, and expose agent-to-agent conversations in a strictly read-only Observer view. Initial deployment is a local Linux/WSL2/macOS host process.

## Decision

1. **Messaging & Orchestration Backbone:** Built-in single-service **Python 3.12+ / FastAPI + SQLite (WAL mode) + Server-Sent Events (SSE)** instead of running an external chat server (Zulip, Mattermost, or Matrix).
2. **Native Agent Integration:** Pluggable `AgentAdapter` interface starting with native non-interactive CLI runners (`claude -p --resume <id> --output-format stream-json --verbose` and `agy -p --resume <id> --output-format stream-json`) using the host's existing native authentication, subscriptions, skills, rules, hooks, and subagents. Never substitute a new session silently if resuming an existing session fails.
3. **Agent Collaboration Protocol:** Local **MCP stdio server** (`ws-team mcp`) plus equivalent CLI helper (`ws-team agent ...`) backed by scoped per-run tokens over the local HTTP API, allowing agents to message humans, initiate private agent-to-agent threads, request peer reviews, and report progress asynchronously with loop/hop limits.
4. **Git Isolation:** Enforced server-side via protected-branch guards, identifiable `ws-team/<agent>/<task>` branches, atomic single-writer checkout leases in SQLite, and temporary Git worktrees (stored under `data/worktrees/`) whenever uncommitted work exists or parallel isolation is needed. Final merge remains strictly human-controlled.
5. **Frontend UI:** **React + TypeScript + Vite** SPA served by FastAPI, implementing the **Maano Instrument** design language (`frontend/src/styles/tokens.css`, self-hosted Maano Grotesk + IBM Plex Mono fonts, mark and favicons) with three primary views: `Messages`, read-only `Observer`, and `Activity`.

## Alternatives Considered

- **Zulip (Docker 5-container stack):** Rejected. High memory/ops overhead (Django + Postgres 14 + RabbitMQ + Redis + Memcached), dual-state sync with local session/worktree tables, and no native non-participant read-only observer model for private bot DMs.
- **Matrix (Continuwuity):** Rejected for v1. Much lighter than Zulip (single Rust binary), but adds Matrix sync/appservice complexity and still lacks a native silent non-participant observer role for private DMs without disabling E2EE and using membership/admin workarounds.
- **Mattermost Team Edition:** Rejected. Requires PostgreSQL and shares the same Observer privacy workaround and dual-state friction when paired with a custom UI.
- **`mcp_agent_mail`:** Used as a reference for the SQLite + MCP + lease pattern, not adopted whole because it uses an email metaphor, assumes always-running terminal agents polling inboxes, and lacks native `claude`/`agy` session discovery and async wake-on-message orchestration.
- **ACP (`agy acp` / `claude-agent-acp`) as initial transport:** Deferred. Designed for persistent IDE connections; native `-p --resume` exits cleanly between messages (matching the async non-idle requirement) and avoids third-party bridge drift for Claude session resumption. Extensible later as another `AgentAdapter`.

## Consequences

- **Positive:** Single lightweight process (~40 MB RAM), zero Docker dependency locally, airtight read-only Observer isolation, one transactional database for messages/sessions/runs/leases/reviews, direct host access to native `claude` and `agy` binaries and session stores.
- **Trade-offs:** No third-party mobile chat client (Element/Zulip) out of the box; mobile access uses the responsive web UI when accessed over a private network (for example, Tailscale).
- **Reversibility:** High. Messaging, adapters, and persistence are separated behind clean modules; adding mobile push notifications (ntfy/PWA), an ACP adapter, or additional agents (Codex, OpenCode) requires no redesign.

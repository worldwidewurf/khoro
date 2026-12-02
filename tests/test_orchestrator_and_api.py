"""End-to-end async orchestrator, MCP JSON-RPC, strict resume, and review workflow tests."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from ws_team.adapters.base import AdapterRegistry, TurnRequest, TurnResult
from ws_team.config import Settings
from ws_team.db import Database
from ws_team.events import EventHub
from ws_team.mcp_server import BridgeClient, handle_rpc_request
from ws_team.models import (
    AdapterHealth,
    AgentSendMessageRequest,
    BindSessionRequest,
    CreateTaskRequest,
    DiscoveredSession,
    RequestReviewInput,
    SubmitReviewVerdictInput,
)
from ws_team.orchestrator import Orchestrator
from ws_team.store import Store


class FakeAdapter:
    def __init__(self, kind: str, handler):
        self.kind = kind
        self.handler = handler
        self.requests: list[TurnRequest] = []

    def check_health(self) -> AdapterHealth:
        return AdapterHealth(adapter_kind=self.kind, available=True, detail="fake")

    def discover_sessions(self, limit: int = 50) -> list[DiscoveredSession]:
        return []

    async def run_turn(self, request: TurnRequest) -> TurnResult:
        self.requests.append(request)
        return await self.handler(request)


async def _wait_for_idle(orch: Orchestrator, timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while orch._background_tasks:
        if asyncio.get_running_loop().time() > deadline:
            raise TimeoutError("Background tasks did not settle in time.")
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_human_to_claude_to_antigravity_private_observer_flow(tmp_path: Path) -> None:
    cfg = Settings(
        db_path=tmp_path / "db.sqlite", worktree_root=tmp_path / "wt", default_workspace=tmp_path
    )
    store = Store(Database(cfg.db_path), cfg)
    events = EventHub()
    registry = AdapterRegistry()
    orch_holder: dict[str, Orchestrator] = {}

    async def claude_handler(req: TurnRequest) -> TurnResult:
        orch = orch_holder["orch"]
        ctx = orch.authenticate_run_token(req.bridge_env["WS_TEAM_TOKEN"])
        assert ctx is not None

        if "Ask Antigravity" in req.prompt:
            orch.handle_agent_message(
                ctx,
                AgentSendMessageRequest(
                    to_agent_id="antigravity",
                    title="API design check",
                    content="Antigravity, should we use SSE or WebSockets for WS Team?",
                ),
            )
            return TurnResult(
                ok=True,
                session_id="claude-sess-1",
                response_text="Reached out to Antigravity privately; I will summarize once we align.",
            )

        # Second turn: Claude received Antigravity's reply in the private thread!
        human_dm = next(
            c
            for c in store.list_conversations(visibility="human")
            if c.kind == "dm" and any(p.participant_id == "claude" for p in c.participants)
        )
        orch.handle_agent_message(
            ctx,
            AgentSendMessageRequest(
                conversation_id=human_dm.id,
                content="Antigravity and I aligned on SSE for unidirectional live updates.",
                expect_reply=False,
            ),
        )
        return TurnResult(
            ok=True,
            session_id="claude-sess-1",
            response_text="Agreed on SSE. Reporting back to the owner. [DONE]",
        )

    async def agy_handler(req: TurnRequest) -> TurnResult:
        return TurnResult(
            ok=True,
            session_id="agy-sess-1",
            response_text="SSE is simpler and fits read-only Observer + Activity streams cleanly.",
        )

    claude_adapter = FakeAdapter("claude_code", claude_handler)
    agy_adapter = FakeAdapter("antigravity", agy_handler)
    registry.register(claude_adapter)
    registry.register(agy_adapter)

    orch = Orchestrator(store=store, adapters=registry, events=events, settings=cfg)
    orch_holder["orch"] = orch

    claude_dm = next(
        c
        for c in store.list_conversations(visibility="human")
        if c.kind == "dm" and any(p.participant_id == "claude" for p in c.participants)
    )
    orch.handle_human_message(
        claude_dm.id, "Ask Antigravity whether SSE or WebSockets fits better."
    )
    await _wait_for_idle(orch)

    # Session continuity: first turn promoted both agents to strict resume mode, and Claude's 2nd turn resumed claude-sess-1!
    assert len(claude_adapter.requests) == 2
    assert claude_adapter.requests[0].session_mode == "new"
    assert claude_adapter.requests[1].session_mode == "resume"
    assert claude_adapter.requests[1].resume_session_id == "claude-sess-1"

    assert len(agy_adapter.requests) == 1
    assert store.get_agent("antigravity").bound_session_id == "agy-sess-1"

    # Observer sees the private agent-to-agent conversation with 3 messages (Claude -> Agy -> Claude).
    observer_convs = store.list_conversations(visibility="agent_private")
    assert len(observer_convs) == 1
    obs_msgs = store.list_messages(observer_convs[0].id)
    assert [m.sender_id for m in obs_msgs] == ["claude", "antigravity", "claude"]
    assert "[DONE]" not in obs_msgs[-1].content

    # Human DM received Claude's final summary.
    dm_msgs = store.list_messages(claude_dm.id)
    assert any("aligned on SSE" in m.content for m in dm_msgs)


@pytest.mark.asyncio
async def test_failed_session_resume_never_substitutes_new_session(tmp_path: Path) -> None:
    cfg = Settings(
        db_path=tmp_path / "db.sqlite", worktree_root=tmp_path / "wt", default_workspace=tmp_path
    )
    store = Store(Database(cfg.db_path), cfg)
    store.bind_agent_session(
        "claude",
        BindSessionRequest(
            session_mode="resume", session_id="missing-sess-999", workspace_path=str(tmp_path)
        ),
    )

    async def failing_handler(req: TurnRequest) -> TurnResult:
        assert req.session_mode == "resume"
        assert req.resume_session_id == "missing-sess-999"
        return TurnResult(
            ok=False, error="Session missing-sess-999 not found (no new session substituted)"
        )

    registry = AdapterRegistry()
    registry.register(FakeAdapter("claude_code", failing_handler))
    registry.register(FakeAdapter("antigravity", failing_handler))
    orch = Orchestrator(store=store, adapters=registry, events=EventHub(), settings=cfg)

    claude_dm = next(
        c
        for c in store.list_conversations(visibility="human")
        if c.kind == "dm" and any(p.participant_id == "claude" for p in c.participants)
    )
    orch.handle_human_message(claude_dm.id, "Continue our work")
    await _wait_for_idle(orch)

    agent = store.get_agent("claude")
    assert agent is not None
    assert agent.status == "error"
    assert agent.session_mode == "resume"
    assert agent.bound_session_id == "missing-sess-999"

    runs = store.list_runs()
    assert runs[0].status == "failed"
    assert "missing-sess-999" in (runs[0].error_message or "")


@pytest.mark.asyncio
async def test_empty_response_with_no_bridge_action_surfaces_error(tmp_path: Path) -> None:
    cfg = Settings(
        db_path=tmp_path / "empty.db", worktree_root=tmp_path / "wt", default_workspace=tmp_path
    )
    store = Store(Database(cfg.db_path), cfg)

    async def empty_handler(req: TurnRequest) -> TurnResult:
        return TurnResult(ok=True, session_id="agy-empty-1", response_text="")

    registry = AdapterRegistry()
    registry.register(FakeAdapter("claude_code", empty_handler))
    registry.register(FakeAdapter("antigravity", empty_handler))
    orch = Orchestrator(store=store, adapters=registry, events=EventHub(), settings=cfg)

    agy_dm = next(
        c
        for c in store.list_conversations(visibility="human")
        if c.kind == "dm" and any(p.participant_id == "antigravity" for p in c.participants)
    )
    orch.handle_human_message(agy_dm.id, "Personalize your profile")
    await _wait_for_idle(orch)

    runs = store.list_runs()
    assert runs[0].status == "failed"
    assert "without a reply" in (runs[0].error_message or "").lower()
    msgs = store.list_messages(agy_dm.id)
    assert any(m.kind == "error" for m in msgs)


def test_bridge_client_reads_ephemeral_runtime_context_file(tmp_path: Path) -> None:
    import json

    rt = tmp_path / "antigravity.json"
    rt.write_text(json.dumps({"url": "http://127.0.0.1:4310", "token": "ephemeral-tok"}))
    client = BridgeClient(runtime_context_path=rt)
    assert client._resolve_credentials() == ("http://127.0.0.1:4310", "ephemeral-tok")

    rt.unlink()
    assert client._resolve_credentials() == ("", "")


@pytest.mark.asyncio
async def test_engineering_task_and_independent_peer_review_forces_readonly_reviewer(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "sample-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "WS Dev"], cwd=str(repo), check=True)
    (repo / "README.md").write_text("# sample\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    cfg = Settings(
        db_path=tmp_path / "db.sqlite", worktree_root=tmp_path / "wt", default_workspace=repo
    )
    store = Store(Database(cfg.db_path), cfg)
    registry = AdapterRegistry()
    orch_holder: dict[str, Orchestrator] = {}

    async def claude_handler(req: TurnRequest) -> TurnResult:
        return TurnResult(ok=True, session_id="c-1", response_text="Implemented feature on branch.")

    async def agy_handler(req: TurnRequest) -> TurnResult:
        # Reviewer MUST be invoked in read-only plan permission mode!
        assert req.permission_mode == "plan"
        orch = orch_holder["orch"]
        ctx = orch.authenticate_run_token(req.bridge_env["WS_TEAM_TOKEN"])
        assert ctx is not None
        reviews = store.list_reviews()
        orch.submit_peer_review(
            "antigravity",
            reviews[0].id,
            SubmitReviewVerdictInput(verdict="approved", feedback="Clean diff, tests pass."),
            ctx=ctx,
        )
        return TurnResult(ok=True, session_id="a-1", response_text="Approved. [DONE]")

    registry.register(FakeAdapter("claude_code", claude_handler))
    registry.register(FakeAdapter("antigravity", agy_handler))
    orch = Orchestrator(store=store, adapters=registry, events=EventHub(), settings=cfg)
    orch_holder["orch"] = orch

    task = orch.create_engineering_task(
        CreateTaskRequest(
            title="Implement health endpoint",
            description="Add /health",
            repo_path=str(repo),
            owner_agent_id="claude",
            reviewer_agent_id="antigravity",
            force_worktree=True,
            auto_dispatch=True,
        )
    )
    await _wait_for_idle(orch)
    assert task.branch_name.startswith("ws-team/claude/")
    assert task.is_worktree is True

    review = orch.request_peer_review(
        "claude",
        RequestReviewInput(
            task_id=task.id,
            reviewer_agent_id="antigravity",
            summary="Please review the health endpoint implementation.",
        ),
    )
    await _wait_for_idle(orch)

    updated_review = store.get_review(review.id)
    updated_task = store.get_task(task.id)
    assert updated_review is not None and updated_review.status == "approved"
    assert updated_task is not None and updated_task.status == "ready_for_human_merge"
    # Review conversation is strictly agent-private (visible in Observer).
    assert any(
        c.id == review.conversation_id for c in store.list_conversations(visibility="agent_private")
    )


def test_mcp_stdio_jsonrpc_handshake_and_tools_list() -> None:
    bridge = BridgeClient(base_url="", token="")
    init_resp = handle_rpc_request(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, bridge
    )
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "ws-team-mcp"

    tools_resp = handle_rpc_request(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, bridge
    )
    assert tools_resp is not None
    tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert {"ws_team_send_message", "ws_team_list_agents", "ws_team_request_review"}.issubset(
        tool_names
    )


def test_http_post_message_dispatches_async_agent_turn(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from ws_team.app import create_app

    cfg = Settings(
        db_path=tmp_path / "http.db",
        worktree_root=tmp_path / "wt",
        default_workspace=tmp_path,
        frontend_dist_dir=tmp_path / "no-dist",
    )
    registry = AdapterRegistry()

    async def quick_reply(req: TurnRequest) -> TurnResult:
        return TurnResult(ok=True, session_id="http-sess-1", response_text="Ack from HTTP route")

    registry.register(FakeAdapter("claude_code", quick_reply))
    registry.register(FakeAdapter("antigravity", quick_reply))
    app = create_app(settings=cfg, adapters=registry)

    with TestClient(app) as client:
        convs = client.get("/api/conversations").json()
        claude_dm = next(
            c
            for c in convs
            if c["kind"] == "dm" and any(p["participant_id"] == "claude" for p in c["participants"])
        )
        post_resp = client.post(
            f"/api/conversations/{claude_dm['id']}/messages",
            json={"content": "Ping over HTTP"},
        )
        assert post_resp.status_code == 201
        # Wait briefly for async turn task inside TestClient portal to finish.
        import time

        for _ in range(50):
            msgs = client.get(f"/api/conversations/{claude_dm['id']}/messages").json()
            if any(m["content"] == "Ack from HTTP route" for m in msgs):
                break
            time.sleep(0.02)
        assert any(m["content"] == "Ack from HTTP route" for m in msgs)


def test_http_agent_bridge_resolves_token_dependency_without_422(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from ws_team.app import create_app
    from ws_team.orchestrator import ActiveRunContext

    cfg = Settings(
        db_path=tmp_path / "bridge.db",
        worktree_root=tmp_path / "wt",
        default_workspace=tmp_path,
        frontend_dist_dir=tmp_path / "no-dist",
    )
    registry = AdapterRegistry()

    async def noop_reply(req: TurnRequest) -> TurnResult:
        return TurnResult(ok=True, session_id="bridge-sess", response_text="Done. [DONE]")

    registry.register(FakeAdapter("claude_code", noop_reply))
    registry.register(FakeAdapter("antigravity", noop_reply))
    app = create_app(settings=cfg, adapters=registry)

    with TestClient(app) as client:
        # Missing token returns 401 (never 422 missing query param 'ctx')
        unauth = client.post(
            "/api/agent-bridge/messages",
            json={"to_agent_id": "antigravity", "content": "hi"},
        )
        assert unauth.status_code == 401

        # Valid scoped run token succeeds with 201 and opens an Observer thread
        orch: Orchestrator = app.state.orchestrator
        orch._active_tokens["test-run-token"] = ActiveRunContext(
            run_id="run-1",
            agent_id="claude",
            conversation_id="conv-1",
            task_id=None,
        )
        try:
            ok_resp = client.post(
                "/api/agent-bridge/messages",
                headers={"X-WS-Team-Token": "test-run-token"},
                json={"to_agent_id": "antigravity", "content": "Hello peer", "expect_reply": False},
            )
            assert ok_resp.status_code == 201, ok_resp.text
            body = ok_resp.json()
            assert body["visibility"] == "agent_private"

            agents_resp = client.get(
                "/api/agent-bridge/agents",
                headers={"X-WS-Team-Token": "test-run-token"},
            )
            assert agents_resp.status_code == 200
            assert len(agents_resp.json()) == 2
        finally:
            orch._active_tokens.pop("test-run-token", None)


def test_bind_session_auto_syncs_workspace_and_title_when_switching_sessions(
    tmp_path: Path,
) -> None:
    from fastapi.testclient import TestClient

    from ws_team.app import create_app

    old_ws = tmp_path / "ws-team"
    target_ws = tmp_path / "target-repo"
    custom_ws = tmp_path / "custom-override"
    old_ws.mkdir()
    target_ws.mkdir()
    custom_ws.mkdir()

    cfg = Settings(
        db_path=tmp_path / "bind.db",
        worktree_root=tmp_path / "wt",
        default_workspace=old_ws,
        frontend_dist_dir=tmp_path / "no-dist",
    )

    class LookupFakeAdapter(FakeAdapter):
        def lookup_session(self, session_id: str) -> DiscoveredSession | None:
            if session_id == "target-sess-1":
                return DiscoveredSession(
                    adapter_kind=self.kind,
                    session_id="target-sess-1",
                    title="Target Repo Feature",
                    workspace_path=str(target_ws),
                    modified_at="2026-12-02T06:00:00+00:00",
                )
            return None

    async def noop_reply(req: TurnRequest) -> TurnResult:
        return TurnResult(ok=True, session_id="target-sess-1", response_text="OK")

    registry = AdapterRegistry()
    registry.register(LookupFakeAdapter("claude_code", noop_reply))
    registry.register(FakeAdapter("antigravity", noop_reply))
    app = create_app(settings=cfg, adapters=registry)

    with TestClient(app) as client:
        # Client switches to target-sess-1 while still passing stale old_ws as workspace_path.
        resp = client.post(
            "/api/agents/claude/session",
            json={
                "session_mode": "resume",
                "session_id": "target-sess-1",
                "session_title": None,
                "workspace_path": str(old_ws),
                "permission_mode": "auto",
            },
        )
        assert resp.status_code == 200, resp.text
        updated = resp.json()
        assert updated["bound_session_id"] == "target-sess-1"
        assert updated["bound_session_title"] == "Target Repo Feature"
        assert updated["bound_workspace_path"] == str(target_ws)

        # Explicit custom override to a different path is respected.
        override_resp = client.post(
            "/api/agents/claude/session",
            json={
                "session_mode": "resume",
                "session_id": "target-sess-1",
                "workspace_path": str(custom_ws),
                "permission_mode": "auto",
            },
        )
        assert override_resp.status_code == 200, override_resp.text
        assert override_resp.json()["bound_workspace_path"] == str(custom_ws)


@pytest.mark.asyncio
async def test_live_run_progress_tracks_stream_events_and_clears_on_finish(tmp_path: Path) -> None:
    from ws_team.adapters.base import RunProgressEvent

    cfg = Settings(
        db_path=tmp_path / "live.db",
        worktree_root=tmp_path / "wt",
        default_workspace=tmp_path,
    )
    store = Store(Database(cfg.db_path), cfg)
    events = EventHub()
    registry = AdapterRegistry()

    gate = asyncio.Event()
    saw_progress = asyncio.Event()

    async def slow_streaming_handler(req: TurnRequest) -> TurnResult:
        if req.on_progress:
            req.on_progress(RunProgressEvent(kind="tool", tool_name="Bash", summary="Bash: pytest"))
        saw_progress.set()
        await gate.wait()
        return TurnResult(ok=True, session_id="live-sess-1", response_text="All green.")

    registry.register(FakeAdapter("claude_code", slow_streaming_handler))
    registry.register(FakeAdapter("antigravity", slow_streaming_handler))
    orch = Orchestrator(store=store, adapters=registry, events=events, settings=cfg)

    dm = next(
        c
        for c in store.list_conversations(visibility="human")
        if c.kind == "dm" and any(p.participant_id == "claude" for p in c.participants)
    )
    orch.handle_human_message(dm.id, "Run tests")
    await asyncio.wait_for(saw_progress.wait(), timeout=2.0)

    live = orch.list_live_runs()
    assert len(live) == 1
    assert live[0]["agent_id"] == "claude"
    assert live[0]["step_count"] == 1
    assert live[0]["current_summary"] == "Bash: pytest"
    assert any(e["summary"] == "Bash: pytest" for e in live[0]["events"])

    gate.set()
    await _wait_for_idle(orch)
    assert orch.list_live_runs() == []


def test_dynamic_agent_seeding_create_and_delete_api(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from ws_team.app import create_app

    cfg = Settings(
        db_path=tmp_path / "dynamic.db",
        worktree_root=tmp_path / "wt",
        default_workspace=tmp_path,
        frontend_dist_dir=tmp_path / "no-dist",
    )

    class ConfigurableAdapter(FakeAdapter):
        def __init__(self, kind: str, available: bool, display_name: str, default_id: str):
            super().__init__(kind, self._noop)
            self._available = available
            self._display_name = display_name
            self._default_id = default_id

        @staticmethod
        async def _noop(req: TurnRequest) -> TurnResult:
            return TurnResult(ok=True, session_id="s-1", response_text="OK")

        def check_health(self) -> AdapterHealth:
            return AdapterHealth(
                adapter_kind=self.kind,
                display_name=self._display_name,
                default_agent_id=self._default_id,
                binary_name=self._default_id,
                available=self._available,
                detail="ok" if self._available else "missing",
            )

    registry = AdapterRegistry()
    registry.register(ConfigurableAdapter("codex", True, "OpenAI Codex CLI", "codex"))
    registry.register(ConfigurableAdapter("hermes", False, "Hermes Agent", "hermes"))
    app = create_app(settings=cfg, adapters=registry)

    with TestClient(app) as client:
        # Fresh DB auto-seeds only available adapters (codex, not missing hermes).
        agents = client.get("/api/agents").json()
        assert [a["id"] for a in agents] == ["codex"]

        # Adapters endpoint returns available harnesses first.
        adapters = client.get("/api/adapters").json()
        assert adapters[0]["adapter_kind"] == "codex"
        assert adapters[0]["available"] is True

        # User can add a second bot on the same CLI or any registered harness.
        created = client.post(
            "/api/agents",
            json={
                "id": "codex-2",
                "display_name": "Codex Reviewer",
                "adapter_kind": "codex",
                "role": "Code Reviewer",
                "permission_mode": "plan",
            },
        )
        assert created.status_code == 201, created.text
        assert {a["id"] for a in client.get("/api/agents").json()} == {"codex", "codex-2"}

        # User can cleanly remove an idle agent and its DM.
        deleted = client.delete("/api/agents/codex-2")
        assert deleted.status_code == 200, deleted.text
        assert [a["id"] for a in client.get("/api/agents").json()] == ["codex"]


def test_fresh_db_with_zero_installed_adapters_starts_cleanly(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from ws_team.app import create_app

    cfg = Settings(
        db_path=tmp_path / "zero-cli.db",
        worktree_root=tmp_path / "wt",
        default_workspace=tmp_path,
        frontend_dist_dir=tmp_path / "no-dist",
    )

    class MissingAdapter(FakeAdapter):
        def __init__(self, kind: str):
            super().__init__(kind, self._noop)

        @staticmethod
        async def _noop(req: TurnRequest) -> TurnResult:
            return TurnResult(ok=True, session_id="s-0", response_text="OK")

        def check_health(self) -> AdapterHealth:
            return AdapterHealth(
                adapter_kind=self.kind,
                display_name="Hermes Agent",
                default_agent_id="hermes",
                binary_name="hermes",
                available=False,
                detail="missing",
            )

    registry = AdapterRegistry()
    registry.register(MissingAdapter("hermes"))
    app = create_app(settings=cfg, adapters=registry)

    with TestClient(app) as client:
        # Boots cleanly with zero agents while keeping #watercooler and #general channels.
        assert client.get("/api/agents").json() == []
        channels = [c["title"] for c in client.get("/api/conversations").json()]
        assert "watercooler" in channels and "general" in channels

        # Adding an agent later joins both channels and opens its DM.
        created = client.post(
            "/api/agents",
            json={
                "id": "hermes",
                "display_name": "Hermes",
                "adapter_kind": "hermes",
                "role": "Software Engineer",
                "permission_mode": "accept_edits",
            },
        )
        assert created.status_code == 201, created.text
        convs = client.get("/api/conversations").json()
        assert any(c["kind"] == "dm" for c in convs)
        watercooler = next(c for c in convs if c["title"] == "watercooler")
        assert any(p["participant_id"] == "hermes" for p in watercooler["participants"])

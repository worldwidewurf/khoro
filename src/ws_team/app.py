"""FastAPI application serving REST APIs, strictly read-only Observer APIs, SSE, and Maano UI."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from ws_team.adapters import AdapterRegistry, build_default_registry
from ws_team.avatars import AvatarError, download_preview_avatar, search_online_avatars
from ws_team.config import Settings
from ws_team.db import Database
from ws_team.events import EventHub
from ws_team.git_ops import GitPolicyError, get_branch_diff_summary
from ws_team.models import (
    AdapterHealth,
    AgentCommentRequest,
    AgentPostChannelRequest,
    AgentRecord,
    AgentSendMessageRequest,
    AvatarSearchResult,
    BatchCreateAgentsRequest,
    BindSessionRequest,
    ConversationRecord,
    CreateAgentRequest,
    CreateConversationRequest,
    CreateTaskRequest,
    DiscoveredSession,
    HumanProfileRecord,
    MessageRecord,
    PostHumanMessageRequest,
    ReportProgressInput,
    RequestReviewInput,
    ReviewRecord,
    RunRecord,
    SubmitReviewVerdictInput,
    TaskDiffSummary,
    TaskRecord,
    UpdateProfileRequest,
)
from ws_team.orchestrator import ActiveRunContext, Orchestrator
from ws_team.store import LeaseConflictError, ObserverViolationError, Store


def _require_agent_context(
    request: Request,
    x_ws_team_token: str | None = Header(default=None, alias="X-WS-Team-Token"),
) -> ActiveRunContext:
    orchestrator: Orchestrator = request.app.state.orchestrator
    ctx = orchestrator.authenticate_run_token(x_ws_team_token)
    if not ctx:
        raise HTTPException(status_code=401, detail="Invalid or expired agent run token.")
    return ctx


AgentCtx = Annotated[ActiveRunContext, Depends(_require_agent_context)]


def create_app(
    settings: Settings | None = None,
    adapters: AdapterRegistry | None = None,
) -> FastAPI:
    cfg = settings or Settings()
    db = Database(cfg.db_path)
    registry = adapters or build_default_registry(cfg)
    with db.connection() as conn:
        row = conn.execute("SELECT COUNT(*) AS count FROM agents").fetchone()
        db_has_agents = bool(row and row["count"] > 0)
    seed_adapters = (
        None if (db_has_agents or not registry.list_kinds()) else registry.health_report()
    )
    store = Store(db, cfg, seed_adapters=seed_adapters)
    events = EventHub()
    orchestrator = Orchestrator(store=store, adapters=registry, events=events, settings=cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        orchestrator.bind_loop(asyncio.get_running_loop())
        yield
        await orchestrator.shutdown()

    app = FastAPI(title="Khoro", version="0.1.0", lifespan=lifespan)
    app.state.settings = cfg
    app.state.store = store
    app.state.adapters = registry
    app.state.events = events
    app.state.orchestrator = orchestrator

    # ── Health & Live SSE Stream ──────────────────────────────────────────

    @app.get("/api/health")
    def get_health() -> dict[str, object]:
        return {
            "status": "ok",
            "adapters": [h.model_dump() for h in registry.health_report()],
        }

    @app.get("/api/adapters", response_model=list[AdapterHealth])
    def list_adapters() -> list[AdapterHealth]:
        report = registry.health_report()
        report.sort(
            key=lambda h: (
                0 if h.available else 1,
                0 if h.category == "native" else 1,
                (h.display_name or h.adapter_kind).lower(),
            )
        )
        return report

    @app.get("/api/events")
    async def stream_events() -> StreamingResponse:
        return StreamingResponse(
            events.subscribe(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ── Agents & Native Session Discovery / Binding ───────────────────────

    @app.get("/api/agents", response_model=list[AgentRecord])
    def list_agents() -> list[AgentRecord]:
        return store.list_agents()

    @app.post("/api/agents", response_model=AgentRecord, status_code=201)
    def create_agent(req: CreateAgentRequest) -> AgentRecord:
        try:
            registry.get(req.adapter_kind)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if store.get_agent(req.id):
            raise HTTPException(status_code=409, detail=f"Agent '{req.id}' already exists.")
        agent = store.create_agent(req)
        store.add_agent_to_channels(agent.id)
        dm = store.create_conversation(
            kind="dm",
            title=agent.display_name,
            visibility="human",
            agent_ids=[agent.id],
            include_human=True,
        )
        events.publish("agent.updated", agent.model_dump())
        events.publish("conversation.updated", dm.model_dump())
        return agent

    @app.post("/api/agents/batch", response_model=list[AgentRecord], status_code=201)
    def create_agents_batch(req: BatchCreateAgentsRequest) -> list[AgentRecord]:
        created: list[AgentRecord] = []
        for item in req.agents:
            try:
                registry.get(item.adapter_kind)
            except KeyError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if store.get_agent(item.id):
                raise HTTPException(status_code=409, detail=f"Agent '{item.id}' already exists.")
        for item in req.agents:
            agent = store.create_agent(item)
            store.add_agent_to_channels(agent.id)
            dm = store.create_conversation(
                kind="dm",
                title=agent.display_name,
                visibility="human",
                agent_ids=[agent.id],
                include_human=True,
            )
            events.publish("agent.updated", agent.model_dump())
            events.publish("conversation.updated", dm.model_dump())
            created.append(agent)
        return created

    @app.delete("/api/agents/{agent_id}")
    def delete_agent(agent_id: str) -> dict[str, object]:
        try:
            removed = store.delete_agent(agent_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not removed:
            raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found.")
        events.publish("agent.updated", {"id": agent_id, "deleted": True})
        events.publish("conversation.updated", {"deleted_agent_id": agent_id})
        return {"ok": True, "deleted_id": agent_id}

    # ── Profiles & Safe Local Avatars ─────────────────────────────────────

    @app.get("/api/profile", response_model=HumanProfileRecord)
    def get_human_profile() -> HumanProfileRecord:
        return store.get_human_profile()

    @app.patch("/api/profile", response_model=HumanProfileRecord)
    def update_human_profile(req: UpdateProfileRequest) -> HumanProfileRecord:
        try:
            resolved = orchestrator.resolve_avatar_for_profile("human", req.avatar_url)
        except AvatarError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        updated = store.update_human_profile(req, resolved_avatar_url=resolved)
        events.publish("profile.updated", updated.model_dump())
        return updated

    @app.patch("/api/agents/{agent_id}/profile", response_model=AgentRecord)
    def update_agent_profile(agent_id: str, req: UpdateProfileRequest) -> AgentRecord:
        if not store.get_agent(agent_id):
            raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found.")
        try:
            resolved = orchestrator.resolve_avatar_for_profile(agent_id, req.avatar_url)
            updated = store.update_agent_profile(agent_id, req, resolved_avatar_url=resolved)
        except AvatarError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        events.publish("agent.updated", updated.model_dump())
        return updated

    @app.post("/api/agents/{agent_id}/personalize", response_model=MessageRecord, status_code=201)
    async def personalize_agent_profile(agent_id: str) -> MessageRecord:
        try:
            return orchestrator.invite_agent_personalize(agent_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/avatars/search", response_model=list[AvatarSearchResult])
    def search_avatars_endpoint(
        query: str = Query(min_length=1, max_length=120),
        limit: int = Query(default=6, ge=1, le=12),
    ) -> list[AvatarSearchResult]:
        try:
            items = search_online_avatars(query, limit=limit)
        except AvatarError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return [AvatarSearchResult(**item) for item in items]

    @app.get("/api/avatars/{filename}")
    def serve_avatar(filename: str):
        if "/" in filename or "\\" in filename or ".." in filename or not filename:
            raise HTTPException(status_code=400, detail="Invalid avatar filename.")
        root = cfg.avatars_dir.resolve()
        candidate = (root / filename).resolve()
        if not str(candidate).startswith(str(root)) or not candidate.is_file():
            raise HTTPException(status_code=404, detail="Avatar not found.")
        return FileResponse(
            str(candidate),
            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "public, max-age=86400"},
        )

    @app.get("/api/sessions/discover", response_model=list[DiscoveredSession])
    def discover_sessions(
        adapter_kind: str | None = Query(default=None),
        limit: int = Query(default=40, ge=1, le=200),
    ) -> list[DiscoveredSession]:
        results: list[DiscoveredSession] = []
        kinds = [adapter_kind] if adapter_kind else registry.list_kinds()
        for kind in kinds:
            try:
                adapter = registry.get(kind)
            except KeyError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            results.extend(adapter.discover_sessions(limit=limit))
        results.sort(key=lambda s: s.modified_at, reverse=True)
        return results[:limit]

    @app.post("/api/agents/{agent_id}/session", response_model=AgentRecord)
    def bind_agent_session(agent_id: str, req: BindSessionRequest) -> AgentRecord:
        existing = store.get_agent(agent_id)
        if not existing:
            raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found.")

        resolved_req = req
        if req.session_mode == "resume" and req.session_id and req.session_id.strip():
            cleaned_id = req.session_id.strip()
            discovered: DiscoveredSession | None = None
            try:
                adapter = registry.get(existing.adapter_kind)
            except KeyError:
                adapter = None
            lookup_fn = getattr(adapter, "lookup_session", None) if adapter else None
            if callable(lookup_fn):
                discovered = lookup_fn(cleaned_id)
            if discovered is not None:
                switching_session = existing.bound_session_id != discovered.session_id
                next_title = req.session_title or discovered.title
                next_workspace = req.workspace_path
                if discovered.workspace_path and (
                    not req.workspace_path
                    or (switching_session and req.workspace_path == existing.bound_workspace_path)
                ):
                    next_workspace = discovered.workspace_path
                resolved_req = req.model_copy(
                    update={
                        "session_id": discovered.session_id,
                        "session_title": next_title,
                        "workspace_path": next_workspace,
                    }
                )

        try:
            updated = store.bind_agent_session(agent_id, resolved_req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        events.publish("agent.updated", updated.model_dump())
        return updated

    # ── Human Messages View (DMs & Group Conversations) ───────────────────

    @app.get("/api/conversations", response_model=list[ConversationRecord])
    def list_human_conversations() -> list[ConversationRecord]:
        return store.list_conversations(visibility="human")

    @app.post("/api/conversations", response_model=ConversationRecord, status_code=201)
    def create_human_conversation(req: CreateConversationRequest) -> ConversationRecord:
        for aid in req.agent_ids:
            if not store.get_agent(aid):
                raise HTTPException(status_code=404, detail=f"Agent '{aid}' not found.")
        conv = store.create_conversation(
            kind=req.kind,
            title=req.title,
            description=req.description,
            visibility="human",
            agent_ids=req.agent_ids,
            include_human=True,
            task_id=req.task_id,
        )
        events.publish("conversation.updated", conv.model_dump())
        return conv

    @app.get("/api/conversations/{conversation_id}/messages", response_model=list[MessageRecord])
    def get_human_conversation_messages(
        conversation_id: str, limit: int = Query(default=200, ge=1, le=500)
    ) -> list[MessageRecord]:
        conv = store.get_conversation(conversation_id)
        if not conv or conv.visibility != "human":
            raise HTTPException(status_code=404, detail="Conversation not found.")
        return store.list_messages(conversation_id, limit=limit)

    @app.post(
        "/api/conversations/{conversation_id}/messages",
        response_model=MessageRecord,
        status_code=201,
    )
    async def post_human_message(
        conversation_id: str, req: PostHumanMessageRequest
    ) -> MessageRecord:
        try:
            return orchestrator.handle_human_message(
                conversation_id,
                req.content,
                parent_message_id=req.parent_message_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ObserverViolationError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    # ── Strictly Read-Only Observer View (Agent-to-Agent Private Threads) ─

    @app.get("/api/observer/conversations", response_model=list[ConversationRecord])
    def list_observer_conversations() -> list[ConversationRecord]:
        return store.list_conversations(visibility="agent_private")

    @app.get(
        "/api/observer/conversations/{conversation_id}/messages",
        response_model=list[MessageRecord],
    )
    def get_observer_messages(
        conversation_id: str, limit: int = Query(default=200, ge=1, le=500)
    ) -> list[MessageRecord]:
        conv = store.get_conversation(conversation_id)
        if not conv or conv.visibility != "agent_private":
            raise HTTPException(status_code=404, detail="Agent-private conversation not found.")
        return store.list_messages(conversation_id, limit=limit)

    # ── Activity View (Runs, Engineering Tasks, Leases, Peer Reviews) ─────

    @app.get("/api/runs", response_model=list[RunRecord])
    def list_runs(limit: int = Query(default=80, ge=1, le=300)) -> list[RunRecord]:
        return store.list_runs(limit=limit)

    @app.get("/api/runs/live")
    def list_live_runs() -> list[dict[str, object]]:
        return orchestrator.list_live_runs()

    @app.get("/api/tasks", response_model=list[TaskRecord])
    def list_tasks() -> list[TaskRecord]:
        return store.list_tasks()

    @app.post("/api/tasks", response_model=TaskRecord, status_code=201)
    async def create_task(req: CreateTaskRequest) -> TaskRecord:
        try:
            return orchestrator.create_engineering_task(req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except LeaseConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (GitPolicyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/tasks/{task_id}/diff", response_model=TaskDiffSummary)
    def get_task_diff(task_id: str) -> TaskDiffSummary:
        task = store.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found.")
        try:
            return get_branch_diff_summary(
                task_id=task.id,
                repo_path=task.repo_path,
                checkout_path=task.checkout_path,
                base_branch=task.base_branch,
                branch_name=task.branch_name,
            )
        except GitPolicyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/tasks/{task_id}/cleanup", response_model=TaskRecord)
    def cleanup_task(task_id: str, force: bool = Query(default=False)) -> TaskRecord:
        try:
            return orchestrator.cleanup_task(task_id, force=force)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except GitPolicyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/tasks/{task_id}/request-review", response_model=ReviewRecord, status_code=201)
    async def human_trigger_review(task_id: str, req: RequestReviewInput) -> ReviewRecord:
        task = store.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found.")
        try:
            return orchestrator.request_peer_review(
                task.owner_agent_id,
                RequestReviewInput(
                    task_id=task.id,
                    reviewer_agent_id=req.reviewer_agent_id,
                    summary=req.summary,
                ),
            )
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/reviews", response_model=list[ReviewRecord])
    def list_reviews() -> list[ReviewRecord]:
        return store.list_reviews()

    # ── Scoped Agent Bridge API (used by MCP server & agent CLI helper) ───

    @app.get("/api/agent-bridge/agents")
    def bridge_list_agents(
        _ctx: AgentCtx,
    ) -> list[dict[str, object]]:
        return [
            {
                "id": a.id,
                "display_name": a.display_name,
                "adapter_kind": a.adapter_kind,
                "role": a.role,
                "status": a.status,
                "bound_workspace_path": a.bound_workspace_path,
            }
            for a in store.list_agents()
        ]

    @app.get("/api/agent-bridge/conversations")
    def bridge_list_conversations(
        ctx: AgentCtx,
    ) -> list[dict[str, object]]:
        return [c.model_dump() for c in store.list_conversations_for_agent(ctx.agent_id)]

    @app.get("/api/agent-bridge/conversations/{conversation_id}/messages")
    def bridge_read_messages(
        conversation_id: str,
        ctx: AgentCtx,
        limit: int = Query(default=30, ge=1, le=100),
    ) -> list[dict[str, object]]:
        conv = store.get_conversation(conversation_id)
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found.")
        participant_ids = {
            p.participant_id for p in conv.participants if p.participant_type == "agent"
        }
        if ctx.agent_id not in participant_ids:
            raise HTTPException(status_code=403, detail="Not a participant in this conversation.")
        return [m.model_dump() for m in store.list_messages(conversation_id, limit=limit)]

    @app.post("/api/agent-bridge/messages", status_code=201)
    async def bridge_send_message(
        req: AgentSendMessageRequest,
        ctx: AgentCtx,
    ) -> dict[str, object]:
        try:
            return orchestrator.handle_agent_message(ctx, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/agent-bridge/reviews", status_code=201)
    async def bridge_request_review(
        req: RequestReviewInput,
        ctx: AgentCtx,
    ) -> dict[str, object]:
        try:
            review = orchestrator.request_peer_review(ctx.agent_id, req, ctx=ctx)
            return review.model_dump()
        except (KeyError, ValueError, GitPolicyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/agent-bridge/reviews/{review_id}/verdict")
    async def bridge_submit_review(
        review_id: str,
        req: SubmitReviewVerdictInput,
        ctx: AgentCtx,
    ) -> dict[str, object]:
        try:
            review = orchestrator.submit_peer_review(ctx.agent_id, review_id, req, ctx=ctx)
            return review.model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.post("/api/agent-bridge/progress")
    async def bridge_report_progress(
        req: ReportProgressInput,
        ctx: AgentCtx,
    ) -> dict[str, object]:
        try:
            task = orchestrator.report_task_progress(ctx.agent_id, req, ctx=ctx)
            return task.model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/agent-bridge/avatars/search")
    def bridge_search_avatars(
        _ctx: AgentCtx,
        query: str = Query(min_length=1, max_length=120),
        limit: int = Query(default=6, ge=1, le=12),
    ) -> list[dict[str, object]]:
        try:
            return search_online_avatars(query, limit=limit)
        except AvatarError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/agent-bridge/avatars/preview")
    def bridge_preview_avatar(
        payload: dict[str, str],
        _ctx: AgentCtx,
    ) -> dict[str, object]:
        image_url = (payload.get("image_url") or "").strip()
        if not image_url:
            raise HTTPException(status_code=400, detail="image_url is required.")
        try:
            return download_preview_avatar(image_url, cfg.avatars_dir)
        except AvatarError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/agent-bridge/profile")
    async def bridge_update_profile(
        req: UpdateProfileRequest,
        ctx: AgentCtx,
    ) -> dict[str, object]:
        try:
            updated = orchestrator.handle_agent_profile_update(ctx, req)
            return updated.model_dump()
        except AvatarError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/agent-bridge/channels/post", status_code=201)
    async def bridge_post_channel(
        req: AgentPostChannelRequest,
        ctx: AgentCtx,
    ) -> dict[str, object]:
        try:
            return orchestrator.handle_agent_post_channel(ctx, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/agent-bridge/channels/{channel_name}/messages")
    def bridge_read_channel(
        channel_name: str,
        _ctx: AgentCtx,
        limit: int = Query(default=30, ge=1, le=100),
    ) -> dict[str, object]:
        channel = store.get_channel_by_name(channel_name)
        if not channel:
            raise HTTPException(status_code=404, detail=f"Channel '{channel_name}' not found.")
        return {
            "channel": f"#{channel.title}",
            "conversation_id": channel.id,
            "description": channel.description,
            "messages": [m.model_dump() for m in store.list_messages(channel.id, limit=limit)],
        }

    @app.post("/api/agent-bridge/comments", status_code=201)
    async def bridge_comment_on_post(
        req: AgentCommentRequest,
        ctx: AgentCtx,
    ) -> dict[str, object]:
        try:
            return orchestrator.handle_agent_comment(ctx, req)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ── Static Frontend SPA Mount (when built) ────────────────────────────

    dist_dir: Path = cfg.frontend_dist_dir
    if dist_dir.is_dir():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")
        fonts_dir = dist_dir / "fonts"
        if fonts_dir.is_dir():
            app.mount("/fonts", StaticFiles(directory=str(fonts_dir)), name="fonts")

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not found.")
            candidate = (dist_dir / full_path).resolve()
            if (
                full_path
                and candidate.is_file()
                and str(candidate).startswith(str(dist_dir.resolve()))
            ):
                return FileResponse(str(candidate))
            return FileResponse(str(dist_dir / "index.html"))

    return app

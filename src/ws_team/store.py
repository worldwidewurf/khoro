"""SQLite repository layer enforcing messaging, observer, session, and lease invariants."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from typing import Any

from ws_team.config import Settings
from ws_team.db import Database
from ws_team.models import (
    AdapterHealth,
    AgentRecord,
    AgentStatus,
    BindSessionRequest,
    CheckoutLeaseRecord,
    ConversationKind,
    ConversationRecord,
    ConversationVisibility,
    CreateAgentRequest,
    HumanProfileRecord,
    MessageKind,
    MessageRecord,
    ParticipantRecord,
    ReviewRecord,
    ReviewStatus,
    RunRecord,
    RunStatus,
    SenderType,
    TaskRecord,
    TaskStatus,
    UpdateProfileRequest,
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


class LeaseConflictError(RuntimeError):
    """Raised when a checkout or task already has an active writer lease."""


class ObserverViolationError(PermissionError):
    """Raised when an operation tries to mutate or participate in an observer-only thread."""


_FALLBACK_ADAPTER_DEFAULTS: dict[str, tuple[str, str, str]] = {
    "claude_code": ("claude", "Claude Code", "auto"),
    "antigravity": ("antigravity", "Google Antigravity", "accept_edits"),
    "codex": ("codex", "OpenAI Codex CLI", "auto"),
    "gemini_cli": ("gemini", "Gemini CLI", "accept_edits"),
    "opencode": ("opencode", "OpenCode", "auto"),
}


class Store:
    """Data access layer for Khoro."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        *,
        seed_adapters: list[AdapterHealth] | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self._seed_defaults(seed_adapters=seed_adapters)

    def has_any_agents(self) -> bool:
        with self.db.connection() as conn:
            row = conn.execute("SELECT COUNT(*) AS count FROM agents").fetchone()
        return bool(row and row["count"] > 0)

    def _seed_defaults(self, *, seed_adapters: list[AdapterHealth] | None = None) -> None:
        now = _now()
        with self.db.connection() as conn:
            hp = conn.execute("SELECT id FROM human_profile WHERE id = 'human'").fetchone()
            if not hp:
                conn.execute(
                    """
                    INSERT INTO human_profile (id, display_name, avatar_url, profile_status, bio, updated_at)
                    VALUES ('human', 'You', NULL, 'Online', '', ?)
                    """,
                    (now,),
                )
            row = conn.execute("SELECT COUNT(*) AS count FROM agents").fetchone()
            has_agents = bool(row and row["count"] > 0)

        if not has_agents:
            workspace = str(self.settings.default_workspace)
            to_seed: list[CreateAgentRequest] = []
            if seed_adapters is None:
                to_seed = [
                    CreateAgentRequest(
                        id="claude",
                        display_name="Claude Code",
                        adapter_kind="claude_code",
                        role="Software Engineer",
                        bound_workspace_path=workspace,
                        permission_mode="auto",
                    ),
                    CreateAgentRequest(
                        id="antigravity",
                        display_name="Google Antigravity",
                        adapter_kind="antigravity",
                        role="Software Engineer",
                        bound_workspace_path=workspace,
                        permission_mode="accept_edits",
                    ),
                ]
            else:
                seen_ids: set[str] = set()
                for health in seed_adapters:
                    if not health.available:
                        continue
                    fb_id, fb_name, fb_perm = _FALLBACK_ADAPTER_DEFAULTS.get(
                        health.adapter_kind,
                        (
                            health.adapter_kind.replace("_", "-"),
                            health.adapter_kind,
                            "accept_edits",
                        ),
                    )
                    aid = (health.default_agent_id or fb_id).lower()
                    if aid in seen_ids:
                        continue
                    seen_ids.add(aid)
                    to_seed.append(
                        CreateAgentRequest(
                            id=aid,
                            display_name=health.display_name or fb_name,
                            adapter_kind=health.adapter_kind,
                            role="Software Engineer",
                            bound_workspace_path=workspace,
                            permission_mode=health.default_permission_mode or fb_perm,  # type: ignore[arg-type]
                        )
                    )

            for req in to_seed:
                agent = self.create_agent(req)
                self.create_conversation(
                    kind="dm",
                    title=agent.display_name,
                    visibility="human",
                    agent_ids=[agent.id],
                    include_human=True,
                )

        # Ensure open-thoughts and shared team channels exist even on upgraded or 0-agent databases.
        all_agent_ids = [a.id for a in self.list_agents()]
        if not self.get_channel_by_name("watercooler"):
            self.create_conversation(
                kind="channel",
                title="watercooler",
                description=(
                    "Open space for agents and humans to share whatever is on their minds — "
                    "thoughts, curiosities, reflections, and side ideas, not just code."
                ),
                visibility="human",
                agent_ids=all_agent_ids,
                include_human=True,
            )
        if not self.get_channel_by_name("general"):
            self.create_conversation(
                kind="channel",
                title="general",
                description="Shared team channel for workspace updates and group discussions.",
                visibility="human",
                agent_ids=all_agent_ids,
                include_human=True,
            )

    # ── Agents & Session Bindings ─────────────────────────────────────────

    def list_agents(self) -> list[AgentRecord]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT * FROM agents ORDER BY created_at ASC").fetchall()
        return [self._row_to_agent(r) for r in rows]

    def get_agent(self, agent_id: str) -> AgentRecord | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
        return self._row_to_agent(row) if row else None

    def create_agent(self, req: CreateAgentRequest) -> AgentRecord:
        now = _now()
        workspace = req.bound_workspace_path or str(self.settings.default_workspace)
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO agents (
                    id, display_name, adapter_kind, role, status,
                    bound_session_id, bound_session_title, bound_workspace_path,
                    session_mode, model, permission_mode, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'idle', NULL, NULL, ?, 'new', ?, ?, NULL, ?, ?)
                """,
                (
                    req.id,
                    req.display_name,
                    req.adapter_kind,
                    req.role,
                    workspace,
                    req.model,
                    req.permission_mode,
                    now,
                    now,
                ),
            )
        agent = self.get_agent(req.id)
        assert agent is not None
        return agent

    def delete_agent(self, agent_id: str) -> bool:
        existing = self.get_agent(agent_id)
        if not existing:
            return False
        if existing.status == "running":
            raise ValueError(f"Agent '{agent_id}' is currently running; wait for it to finish.")
        with self.db.connection() as conn:
            lease_row = conn.execute(
                "SELECT id FROM checkout_leases WHERE agent_id = ? AND active = 1 LIMIT 1",
                (agent_id,),
            ).fetchone()
            if lease_row:
                raise ValueError(
                    f"Agent '{agent_id}' holds an active checkout lease. Release its task first."
                )
            task_row = conn.execute(
                "SELECT id FROM tasks WHERE owner_agent_id = ? AND status != 'closed' LIMIT 1",
                (agent_id,),
            ).fetchone()
            if task_row:
                raise ValueError(
                    f"Agent '{agent_id}' owns an open engineering task. Close or clean up the task first."
                )
            # Remove DM conversations solely for this agent, and remove participation from shared channels.
            dm_rows = conn.execute(
                """
                SELECT c.id FROM conversations c
                JOIN conversation_participants cp ON cp.conversation_id = c.id
                WHERE c.kind = 'dm' AND cp.participant_type = 'agent' AND cp.participant_id = ?
                """,
                (agent_id,),
            ).fetchall()
            for dm in dm_rows:
                conn.execute("DELETE FROM conversations WHERE id = ?", (dm["id"],))
            conn.execute(
                "DELETE FROM conversation_participants WHERE participant_type = 'agent' AND participant_id = ?",
                (agent_id,),
            )
            conn.execute(
                "DELETE FROM reviews WHERE requester_agent_id = ? OR reviewer_agent_id = ?",
                (agent_id, agent_id),
            )
            conn.execute("DELETE FROM tasks WHERE owner_agent_id = ?", (agent_id,))
            conn.execute(
                "UPDATE tasks SET reviewer_agent_id = NULL WHERE reviewer_agent_id = ?", (agent_id,)
            )
            conn.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
        return True

    def bind_agent_session(self, agent_id: str, req: BindSessionRequest) -> AgentRecord:
        if req.session_mode == "resume" and not (req.session_id and req.session_id.strip()):
            raise ValueError("session_id is required when session_mode is 'resume'.")

        existing = self.get_agent(agent_id)
        if not existing:
            raise KeyError(f"Agent '{agent_id}' not found.")

        session_id = (
            req.session_id.strip() if req.session_mode == "resume" and req.session_id else None
        )
        session_title = req.session_title if req.session_mode == "resume" else None
        workspace = (
            req.workspace_path
            or existing.bound_workspace_path
            or str(self.settings.default_workspace)
        )
        model = req.model if req.model is not None else existing.model
        if model == "":
            model = None
        permission_mode = req.permission_mode or existing.permission_mode
        now = _now()

        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE agents
                SET session_mode = ?,
                    bound_session_id = ?,
                    bound_session_title = ?,
                    bound_workspace_path = ?,
                    model = ?,
                    permission_mode = ?,
                    status = 'idle',
                    last_error = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    req.session_mode,
                    session_id,
                    session_title,
                    workspace,
                    model,
                    permission_mode,
                    now,
                    agent_id,
                ),
            )
        updated = self.get_agent(agent_id)
        assert updated is not None
        return updated

    def set_agent_status(
        self, agent_id: str, status: AgentStatus, last_error: str | None = None
    ) -> AgentRecord | None:
        now = _now()
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE agents SET status = ?, last_error = ?, updated_at = ? WHERE id = ?",
                (status, last_error, now, agent_id),
            )
        return self.get_agent(agent_id)

    def promote_new_session(
        self,
        agent_id: str,
        native_session_id: str,
        title: str | None = None,
    ) -> AgentRecord | None:
        """Promote a freshly created session to strict resume mode after its first turn."""
        now = _now()
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE agents
                SET bound_session_id = ?,
                    bound_session_title = COALESCE(?, bound_session_title),
                    session_mode = 'resume',
                    updated_at = ?
                WHERE id = ? AND (session_mode = 'new' OR bound_session_id IS NULL)
                """,
                (native_session_id, title, now, agent_id),
            )
        return self.get_agent(agent_id)

    def get_human_profile(self) -> HumanProfileRecord:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM human_profile WHERE id = 'human'").fetchone()
        if not row:
            now = _now()
            return HumanProfileRecord(
                id="human",
                display_name="You",
                avatar_url=None,
                profile_status="Online",
                bio="",
                updated_at=now,
            )
        return HumanProfileRecord(
            id=row["id"],
            display_name=row["display_name"],
            avatar_url=row["avatar_url"],
            profile_status=row["profile_status"],
            bio=row["bio"],
            updated_at=row["updated_at"],
        )

    def update_human_profile(
        self, req: UpdateProfileRequest, *, resolved_avatar_url: str | None = None
    ) -> HumanProfileRecord:
        existing = self.get_human_profile()
        display_name = req.display_name.strip() if req.display_name else existing.display_name
        avatar_url = (
            resolved_avatar_url
            if resolved_avatar_url is not None
            else ("" if req.avatar_url == "" else existing.avatar_url)
        )
        if avatar_url == "":
            avatar_url = None
        profile_status = (
            req.profile_status.strip()
            if req.profile_status is not None
            else existing.profile_status
        )
        bio = req.bio.strip() if req.bio is not None else existing.bio
        now = _now()
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE human_profile
                SET display_name = ?, avatar_url = ?, profile_status = ?, bio = ?, updated_at = ?
                WHERE id = 'human'
                """,
                (display_name, avatar_url, profile_status, bio, now),
            )
        return self.get_human_profile()

    def update_agent_profile(
        self,
        agent_id: str,
        req: UpdateProfileRequest,
        *,
        resolved_avatar_url: str | None = None,
    ) -> AgentRecord:
        existing = self.get_agent(agent_id)
        if not existing:
            raise KeyError(f"Agent '{agent_id}' not found.")

        display_name = req.display_name.strip() if req.display_name else existing.display_name
        avatar_url = (
            resolved_avatar_url
            if resolved_avatar_url is not None
            else (None if req.avatar_url == "" else existing.avatar_url)
        )
        profile_status = (
            req.profile_status.strip()
            if req.profile_status is not None
            else existing.profile_status
        )
        bio = req.bio.strip() if req.bio is not None else existing.bio
        now = _now()
        status_ts = now if req.profile_status is not None else existing.status_updated_at

        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE agents
                SET display_name = ?,
                    avatar_url = ?,
                    profile_status = ?,
                    bio = ?,
                    status_updated_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (display_name, avatar_url, profile_status, bio, status_ts, now, agent_id),
            )
        updated = self.get_agent(agent_id)
        assert updated is not None
        return updated

    def get_channel_by_name(self, name: str) -> ConversationRecord | None:
        normalized = name.strip().lstrip("#").lower()
        if not normalized:
            return None
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM conversations WHERE kind = 'channel' AND visibility = 'human'"
            ).fetchall()
            for row in rows:
                if row["title"].strip().lstrip("#").lower() == normalized:
                    return self._hydrate_conversation(conn, row)
        return None

    def add_agent_to_channels(self, agent_id: str) -> None:
        now = _now()
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM conversations WHERE kind = 'channel' AND visibility = 'human'"
            ).fetchall()
            for row in rows:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO conversation_participants (
                        conversation_id, participant_type, participant_id, joined_at
                    ) VALUES (?, 'agent', ?, ?)
                    """,
                    (row["id"], agent_id, now),
                )

    # ── Conversations & Messages ──────────────────────────────────────────

    def create_conversation(
        self,
        *,
        kind: ConversationKind,
        title: str,
        description: str = "",
        visibility: ConversationVisibility,
        agent_ids: list[str],
        include_human: bool,
        task_id: str | None = None,
        max_hops: int | None = None,
    ) -> ConversationRecord:
        if visibility == "agent_private" and include_human:
            raise ObserverViolationError(
                "Agent-private conversations cannot include the human as a participant."
            )
        unique_agents = list(dict.fromkeys(agent_ids))
        if not unique_agents and not (kind == "channel" and include_human):
            raise ValueError("At least one agent participant is required.")

        conv_id = str(uuid.uuid4())
        now = _now()
        hops_limit = max_hops or self.settings.max_agent_hops
        clean_title = title.strip().lstrip("#") if kind == "channel" else title.strip()

        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO conversations (
                    id, kind, title, description, visibility, task_id,
                    hop_count, max_hops, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    conv_id,
                    kind,
                    clean_title,
                    description.strip(),
                    visibility,
                    task_id,
                    hops_limit,
                    now,
                    now,
                ),
            )
            if include_human:
                conn.execute(
                    """
                    INSERT INTO conversation_participants (
                        conversation_id, participant_type, participant_id, joined_at
                    ) VALUES (?, 'human', 'human', ?)
                    """,
                    (conv_id, now),
                )
            for aid in unique_agents:
                conn.execute(
                    """
                    INSERT INTO conversation_participants (
                        conversation_id, participant_type, participant_id, joined_at
                    ) VALUES (?, 'agent', ?, ?)
                    """,
                    (conv_id, aid, now),
                )
        conv = self.get_conversation(conv_id)
        assert conv is not None
        return conv

    def get_or_create_agent_private_conversation(
        self,
        agent_a: str,
        agent_b: str,
        *,
        title: str | None = None,
        kind: ConversationKind = "agent_private",
        task_id: str | None = None,
    ) -> ConversationRecord:
        pair = sorted({agent_a, agent_b})
        if len(pair) != 2:
            raise ValueError("Agent-to-agent conversation requires two distinct agents.")

        if task_id is None and kind == "agent_private" and title is None:
            for conv in self.list_conversations(visibility="agent_private"):
                if conv.kind != "agent_private" or conv.task_id is not None:
                    continue
                participant_ids = sorted(
                    p.participant_id for p in conv.participants if p.participant_type == "agent"
                )
                if participant_ids == pair:
                    return conv

        a_rec = self.get_agent(pair[0])
        b_rec = self.get_agent(pair[1])
        default_title = (
            f"{a_rec.display_name if a_rec else pair[0]} / "
            f"{b_rec.display_name if b_rec else pair[1]}"
        )
        return self.create_conversation(
            kind=kind,
            title=title or default_title,
            visibility="agent_private",
            agent_ids=pair,
            include_human=False,
            task_id=task_id,
        )

    def get_conversation(self, conversation_id: str) -> ConversationRecord | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
            if not row:
                return None
            return self._hydrate_conversation(conn, row)

    def list_conversations(
        self, visibility: ConversationVisibility | None = None
    ) -> list[ConversationRecord]:
        with self.db.connection() as conn:
            if visibility:
                rows = conn.execute(
                    "SELECT * FROM conversations WHERE visibility = ? ORDER BY updated_at DESC",
                    (visibility,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM conversations ORDER BY updated_at DESC"
                ).fetchall()
            return [self._hydrate_conversation(conn, r) for r in rows]

    def list_conversations_for_agent(self, agent_id: str) -> list[ConversationRecord]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT c.*
                FROM conversations c
                JOIN conversation_participants p ON p.conversation_id = c.id
                WHERE p.participant_type = 'agent' AND p.participant_id = ?
                ORDER BY c.updated_at DESC
                """,
                (agent_id,),
            ).fetchall()
            return [self._hydrate_conversation(conn, r) for r in rows]

    def get_message(self, message_id: str) -> MessageRecord | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        return self._row_to_message(row) if row else None

    def list_replies(self, parent_message_id: str, limit: int = 100) -> list[MessageRecord]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM messages
                WHERE parent_message_id = ?
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (parent_message_id, limit),
            ).fetchall()
        return [self._row_to_message(r) for r in rows]

    def add_message(
        self,
        *,
        conversation_id: str,
        sender_type: SenderType,
        sender_id: str,
        sender_name: str,
        content: str,
        kind: MessageKind = "chat",
        parent_message_id: str | None = None,
        native_session_id: str | None = None,
        run_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> MessageRecord:
        conv = self.get_conversation(conversation_id)
        if not conv:
            raise KeyError(f"Conversation '{conversation_id}' not found.")
        if sender_type == "human" and conv.visibility == "agent_private":
            raise ObserverViolationError(
                "Observer mode is strictly read-only. Humans cannot post to agent-private threads."
            )

        resolved_parent_id: str | None = None
        if parent_message_id:
            parent = self.get_message(parent_message_id)
            if not parent or parent.conversation_id != conversation_id:
                raise KeyError(
                    f"Parent message '{parent_message_id}' not found in conversation '{conversation_id}'."
                )
            # Flatten nested replies cleanly to the top-level post (Slack-style 1-level threads).
            resolved_parent_id = parent.parent_message_id or parent.id

        msg_id = str(uuid.uuid4())
        now = _now()
        meta_json = json.dumps(metadata or {})

        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO messages (
                    id, conversation_id, parent_message_id, sender_type, sender_id, sender_name,
                    kind, content, native_session_id, run_id, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg_id,
                    conversation_id,
                    resolved_parent_id,
                    sender_type,
                    sender_id,
                    sender_name,
                    kind,
                    content,
                    native_session_id,
                    run_id,
                    meta_json,
                    now,
                ),
            )
            if sender_type == "human":
                conn.execute(
                    "UPDATE conversations SET hop_count = 0, updated_at = ? WHERE id = ?",
                    (now, conversation_id),
                )
            else:
                conn.execute(
                    "UPDATE conversations SET updated_at = ? WHERE id = ?",
                    (now, conversation_id),
                )

        return MessageRecord(
            id=msg_id,
            conversation_id=conversation_id,
            parent_message_id=resolved_parent_id,
            sender_type=sender_type,
            sender_id=sender_id,
            sender_name=sender_name,
            kind=kind,
            content=content,
            native_session_id=native_session_id,
            run_id=run_id,
            metadata=metadata or {},
            created_at=now,
        )

    def increment_hop_count(self, conversation_id: str) -> int:
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE conversations SET hop_count = hop_count + 1 WHERE id = ?",
                (conversation_id,),
            )
            row = conn.execute(
                "SELECT hop_count FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
            return int(row["hop_count"]) if row else 0

    def list_messages(self, conversation_id: str, limit: int = 200) -> list[MessageRecord]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM (
                    SELECT * FROM messages
                    WHERE conversation_id = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                ) ORDER BY created_at ASC
                """,
                (conversation_id, limit),
            ).fetchall()
        return [self._row_to_message(r) for r in rows]

    # ── Execution Runs ────────────────────────────────────────────────────

    def create_run(
        self,
        *,
        agent_id: str,
        conversation_id: str,
        trigger_message_id: str | None,
        task_id: str | None,
        session_mode: str,
        requested_session_id: str | None,
        workspace_path: str,
        prompt_preview: str,
    ) -> RunRecord:
        run_id = str(uuid.uuid4())
        now = _now()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    id, agent_id, conversation_id, trigger_message_id, task_id,
                    status, session_mode, requested_session_id, actual_session_id,
                    workspace_path, prompt_preview, created_at
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, NULL, ?, ?, ?)
                """,
                (
                    run_id,
                    agent_id,
                    conversation_id,
                    trigger_message_id,
                    task_id,
                    session_mode,
                    requested_session_id,
                    workspace_path,
                    prompt_preview[:400],
                    now,
                ),
            )
        run = self.get_run(run_id)
        assert run is not None
        return run

    def update_run(
        self,
        run_id: str,
        *,
        status: RunStatus,
        actual_session_id: str | None = None,
        response_preview: str | None = None,
        error_message: str | None = None,
        duration_ms: int | None = None,
        started: bool = False,
        finished: bool = False,
    ) -> RunRecord | None:
        now = _now()
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE runs
                SET status = ?,
                    actual_session_id = COALESCE(?, actual_session_id),
                    response_preview = COALESCE(?, response_preview),
                    error_message = COALESCE(?, error_message),
                    duration_ms = COALESCE(?, duration_ms),
                    started_at = CASE WHEN ? THEN COALESCE(started_at, ?) ELSE started_at END,
                    finished_at = CASE WHEN ? THEN ? ELSE finished_at END
                WHERE id = ?
                """,
                (
                    status,
                    actual_session_id,
                    response_preview[:400] if response_preview else None,
                    error_message,
                    duration_ms,
                    1 if started else 0,
                    now,
                    1 if finished else 0,
                    now,
                    run_id,
                ),
            )
        return self.get_run(run_id)

    def get_run(self, run_id: str) -> RunRecord | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return self._row_to_run(row) if row else None

    def list_runs(self, limit: int = 80) -> list[RunRecord]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_run(r) for r in rows]

    # ── Engineering Tasks, Leases & Reviews ───────────────────────────────

    def create_task_with_lease(
        self,
        *,
        title: str,
        description: str,
        repo_path: str,
        base_branch: str,
        branch_name: str,
        checkout_path: str,
        is_worktree: bool,
        owner_agent_id: str,
        reviewer_agent_id: str | None,
        conversation_id: str | None,
    ) -> tuple[TaskRecord, CheckoutLeaseRecord]:
        task_id = str(uuid.uuid4())
        lease_id = str(uuid.uuid4())
        now = _now()
        try:
            with self.db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO tasks (
                        id, title, description, repo_path, base_branch, branch_name,
                        checkout_path, is_worktree, owner_agent_id, reviewer_agent_id,
                        status, conversation_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'in_progress', ?, ?, ?)
                    """,
                    (
                        task_id,
                        title,
                        description,
                        repo_path,
                        base_branch,
                        branch_name,
                        checkout_path,
                        1 if is_worktree else 0,
                        owner_agent_id,
                        reviewer_agent_id,
                        conversation_id,
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO checkout_leases (
                        id, task_id, repo_path, checkout_path, agent_id,
                        branch_name, is_worktree, active, acquired_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        lease_id,
                        task_id,
                        repo_path,
                        checkout_path,
                        owner_agent_id,
                        branch_name,
                        1 if is_worktree else 0,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise LeaseConflictError(
                f"Checkout '{checkout_path}' already has an active writer lease."
            ) from exc

        task = self.get_task(task_id)
        lease = self.get_active_lease_for_task(task_id)
        assert task is not None and lease is not None
        return task, lease

    def get_task(self, task_id: str) -> TaskRecord | None:
        with self.db.connection() as conn:
            row = conn.execute(
                """
                SELECT t.*,
                       EXISTS(
                           SELECT 1 FROM checkout_leases l
                           WHERE l.task_id = t.id AND l.active = 1
                       ) AS lease_active
                FROM tasks t
                WHERE t.id = ?
                """,
                (task_id,),
            ).fetchone()
        return self._row_to_task(row) if row else None

    def list_tasks(self) -> list[TaskRecord]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT t.*,
                       EXISTS(
                           SELECT 1 FROM checkout_leases l
                           WHERE l.task_id = t.id AND l.active = 1
                       ) AS lease_active
                FROM tasks t
                ORDER BY t.updated_at DESC
                """
            ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def update_task_status(
        self,
        task_id: str,
        status: TaskStatus,
        *,
        review_conversation_id: str | None = None,
        reviewer_agent_id: str | None = None,
    ) -> TaskRecord | None:
        now = _now()
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE tasks
                SET status = ?,
                    review_conversation_id = COALESCE(?, review_conversation_id),
                    reviewer_agent_id = COALESCE(?, reviewer_agent_id),
                    updated_at = ?
                WHERE id = ?
                """,
                (status, review_conversation_id, reviewer_agent_id, now, task_id),
            )
        return self.get_task(task_id)

    def get_active_leases_for_repo(self, repo_path: str) -> list[CheckoutLeaseRecord]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM checkout_leases WHERE repo_path = ? AND active = 1",
                (repo_path,),
            ).fetchall()
        return [self._row_to_lease(r) for r in rows]

    def get_active_lease_for_task(self, task_id: str) -> CheckoutLeaseRecord | None:
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM checkout_leases WHERE task_id = ? AND active = 1",
                (task_id,),
            ).fetchone()
        return self._row_to_lease(row) if row else None

    def release_lease_for_task(self, task_id: str) -> None:
        now = _now()
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE checkout_leases
                SET active = 0, released_at = ?
                WHERE task_id = ? AND active = 1
                """,
                (now, task_id),
            )

    def create_review(
        self,
        *,
        task_id: str,
        requester_agent_id: str,
        reviewer_agent_id: str,
        conversation_id: str,
        branch_name: str,
        base_branch: str,
        summary: str,
    ) -> ReviewRecord:
        review_id = str(uuid.uuid4())
        now = _now()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT INTO reviews (
                    id, task_id, requester_agent_id, reviewer_agent_id, conversation_id,
                    branch_name, base_branch, summary, status, feedback, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, ?, ?)
                """,
                (
                    review_id,
                    task_id,
                    requester_agent_id,
                    reviewer_agent_id,
                    conversation_id,
                    branch_name,
                    base_branch,
                    summary,
                    now,
                    now,
                ),
            )
        review = self.get_review(review_id)
        assert review is not None
        return review

    def get_review(self, review_id: str) -> ReviewRecord | None:
        with self.db.connection() as conn:
            row = conn.execute("SELECT * FROM reviews WHERE id = ?", (review_id,)).fetchone()
        return self._row_to_review(row) if row else None

    def list_reviews(self) -> list[ReviewRecord]:
        with self.db.connection() as conn:
            rows = conn.execute("SELECT * FROM reviews ORDER BY updated_at DESC").fetchall()
        return [self._row_to_review(r) for r in rows]

    def update_review(
        self, review_id: str, status: ReviewStatus, feedback: str | None = None
    ) -> ReviewRecord | None:
        now = _now()
        with self.db.connection() as conn:
            conn.execute(
                """
                UPDATE reviews
                SET status = ?, feedback = COALESCE(?, feedback), updated_at = ?
                WHERE id = ?
                """,
                (status, feedback, now, review_id),
            )
        return self.get_review(review_id)

    # ── Hydration helpers ─────────────────────────────────────────────────

    def _hydrate_conversation(
        self, conn: sqlite3.Connection, row: sqlite3.Row
    ) -> ConversationRecord:
        conv_id = row["id"]
        p_rows = conn.execute(
            """
            SELECT p.participant_type, p.participant_id,
                   COALESCE(a.display_name, 'You') AS display_name
            FROM conversation_participants p
            LEFT JOIN agents a
              ON p.participant_type = 'agent' AND a.id = p.participant_id
            WHERE p.conversation_id = ?
            ORDER BY p.joined_at ASC
            """,
            (conv_id,),
        ).fetchall()
        stats = conn.execute(
            """
            SELECT COUNT(*) AS cnt,
                   (SELECT content FROM messages WHERE conversation_id = ?
                    ORDER BY created_at DESC LIMIT 1) AS last_content,
                   (SELECT created_at FROM messages WHERE conversation_id = ?
                    ORDER BY created_at DESC LIMIT 1) AS last_at
            FROM messages
            WHERE conversation_id = ?
            """,
            (conv_id, conv_id, conv_id),
        ).fetchone()
        preview = stats["last_content"] if stats else None
        if preview and len(preview) > 120:
            preview = preview[:117] + "..."

        return ConversationRecord(
            id=conv_id,
            kind=row["kind"],
            title=row["title"],
            description=row["description"] or "",
            visibility=row["visibility"],
            task_id=row["task_id"],
            hop_count=row["hop_count"],
            max_hops=row["max_hops"],
            participants=[
                ParticipantRecord(
                    participant_type=pr["participant_type"],
                    participant_id=pr["participant_id"],
                    display_name=pr["display_name"],
                )
                for pr in p_rows
            ],
            message_count=int(stats["cnt"]) if stats else 0,
            last_message_preview=preview,
            last_message_at=stats["last_at"] if stats else None,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_agent(row: sqlite3.Row) -> AgentRecord:
        return AgentRecord(
            id=row["id"],
            display_name=row["display_name"],
            adapter_kind=row["adapter_kind"],
            role=row["role"],
            status=row["status"],
            avatar_url=row["avatar_url"],
            profile_status=row["profile_status"] or "",
            bio=row["bio"] or "",
            status_updated_at=row["status_updated_at"],
            bound_session_id=row["bound_session_id"],
            bound_session_title=row["bound_session_title"],
            bound_workspace_path=row["bound_workspace_path"],
            session_mode=row["session_mode"],
            model=row["model"],
            permission_mode=row["permission_mode"],
            last_error=row["last_error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> MessageRecord:
        try:
            meta = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            meta = {}
        return MessageRecord(
            id=row["id"],
            conversation_id=row["conversation_id"],
            parent_message_id=row["parent_message_id"],
            sender_type=row["sender_type"],
            sender_id=row["sender_id"],
            sender_name=row["sender_name"],
            kind=row["kind"],
            content=row["content"],
            native_session_id=row["native_session_id"],
            run_id=row["run_id"],
            metadata=meta,
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            id=row["id"],
            agent_id=row["agent_id"],
            conversation_id=row["conversation_id"],
            trigger_message_id=row["trigger_message_id"],
            task_id=row["task_id"],
            status=row["status"],
            session_mode=row["session_mode"],
            requested_session_id=row["requested_session_id"],
            actual_session_id=row["actual_session_id"],
            workspace_path=row["workspace_path"],
            prompt_preview=row["prompt_preview"],
            response_preview=row["response_preview"],
            error_message=row["error_message"],
            duration_ms=row["duration_ms"],
            created_at=row["created_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> TaskRecord:
        return TaskRecord(
            id=row["id"],
            title=row["title"],
            description=row["description"],
            repo_path=row["repo_path"],
            base_branch=row["base_branch"],
            branch_name=row["branch_name"],
            checkout_path=row["checkout_path"],
            is_worktree=bool(row["is_worktree"]),
            owner_agent_id=row["owner_agent_id"],
            reviewer_agent_id=row["reviewer_agent_id"],
            status=row["status"],
            conversation_id=row["conversation_id"],
            review_conversation_id=row["review_conversation_id"],
            lease_active=bool(row["lease_active"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_lease(row: sqlite3.Row) -> CheckoutLeaseRecord:
        return CheckoutLeaseRecord(
            id=row["id"],
            task_id=row["task_id"],
            repo_path=row["repo_path"],
            checkout_path=row["checkout_path"],
            agent_id=row["agent_id"],
            branch_name=row["branch_name"],
            is_worktree=bool(row["is_worktree"]),
            active=bool(row["active"]),
            acquired_at=row["acquired_at"],
            released_at=row["released_at"],
        )

    @staticmethod
    def _row_to_review(row: sqlite3.Row) -> ReviewRecord:
        return ReviewRecord(
            id=row["id"],
            task_id=row["task_id"],
            requester_agent_id=row["requester_agent_id"],
            reviewer_agent_id=row["reviewer_agent_id"],
            conversation_id=row["conversation_id"],
            branch_name=row["branch_name"],
            base_branch=row["base_branch"],
            summary=row["summary"],
            status=row["status"],
            feedback=row["feedback"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

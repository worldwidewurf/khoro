"""Asynchronous agent turn scheduler, message router, and collaboration orchestrator."""

from __future__ import annotations

import asyncio
import re
import secrets
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ws_team.adapters import AdapterRegistry, TurnRequest
from ws_team.adapters.base import RunProgressEvent
from ws_team.avatars import download_and_store_avatar
from ws_team.config import Settings
from ws_team.events import EventHub
from ws_team.git_ops import cleanup_task_worktree, get_branch_diff_summary, prepare_task_checkout
from ws_team.models import (
    AgentCommentRequest,
    AgentPostChannelRequest,
    AgentRecord,
    AgentSendMessageRequest,
    ConversationRecord,
    CreateTaskRequest,
    MessageRecord,
    ReportProgressInput,
    RequestReviewInput,
    ReviewRecord,
    SubmitReviewVerdictInput,
    TaskRecord,
    UpdateProfileRequest,
)
from ws_team.store import Store

_DONE_MARKERS = ("[DONE]", "[NO_REPLY_NEEDED]", "[END_THREAD]")


@dataclass(slots=True)
class ActiveRunContext:
    run_id: str
    agent_id: str
    conversation_id: str
    task_id: str | None
    posted_to_current_conv: bool = False
    any_bridge_action: bool = False
    woke_peers: set[str] | None = None

    def __post_init__(self) -> None:
        if self.woke_peers is None:
            self.woke_peers = set()


class Orchestrator:
    """Coordinates async native agent turns, peer-to-peer threads, and engineering workflows."""

    def __init__(
        self,
        store: Store,
        adapters: AdapterRegistry,
        events: EventHub,
        settings: Settings,
    ) -> None:
        self.store = store
        self.adapters = adapters
        self.events = events
        self.settings = settings
        self._agent_locks: dict[str, asyncio.Lock] = {}
        self._active_tokens: dict[str, ActiveRunContext] = {}
        self._live_runs: dict[str, dict[str, Any]] = {}
        self._background_tasks: set[asyncio.Task[None]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def list_live_runs(self) -> list[dict[str, Any]]:
        return [{**entry, "events": list(entry["events"])} for entry in self._live_runs.values()]

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def _lock_for(self, agent_id: str) -> asyncio.Lock:
        lock = self._agent_locks.get(agent_id)
        if lock is None:
            lock = asyncio.Lock()
            self._agent_locks[agent_id] = lock
        return lock

    def authenticate_run_token(self, token: str | None) -> ActiveRunContext | None:
        if not token:
            return None
        return self._active_tokens.get(token)

    def _spawn(self, coro) -> None:
        try:
            running = asyncio.get_running_loop()
            task = running.create_task(coro)
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
            return
        except RuntimeError:
            pass
        if self._loop and not self._loop.is_closed():

            def _schedule() -> None:
                task = self._loop.create_task(coro)  # type: ignore[union-attr]
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)

            self._loop.call_soon_threadsafe(_schedule)
            return
        coro.close()
        raise RuntimeError("No running asyncio event loop available to schedule agent turn.")

    async def shutdown(self) -> None:
        for task in list(self._background_tasks):
            task.cancel()
        if self._background_tasks:
            await asyncio.gather(*self._background_tasks, return_exceptions=True)

    # ── Human Messaging ───────────────────────────────────────────────────

    def handle_human_message(
        self,
        conversation_id: str,
        content: str,
        *,
        parent_message_id: str | None = None,
    ) -> MessageRecord:
        conv = self.store.get_conversation(conversation_id)
        if not conv:
            raise KeyError(f"Conversation '{conversation_id}' not found.")

        human = self.store.get_human_profile()
        msg = self.store.add_message(
            conversation_id=conversation_id,
            sender_type="human",
            sender_id="human",
            sender_name=human.display_name,
            content=content,
            kind="chat",
            parent_message_id=parent_message_id,
        )
        self.events.publish("message.created", msg.model_dump())

        target_ids = self._resolve_human_targets(
            conv, content, parent_message_id=msg.parent_message_id
        )
        for agent_id in target_ids:
            self._enqueue_turn(
                agent_id=agent_id,
                conversation_id=conversation_id,
                trigger_message=msg,
                task_id=conv.task_id,
            )
        return msg

    def _resolve_human_targets(
        self,
        conv: ConversationRecord,
        content: str,
        *,
        parent_message_id: str | None = None,
    ) -> list[str]:
        agent_participants = [p for p in conv.participants if p.participant_type == "agent"]
        if conv.kind == "dm":
            return [p.participant_id for p in agent_participants]

        mentioned = self._extract_mentioned_agents(content, agent_participants)
        if mentioned:
            return mentioned

        if parent_message_id:
            participant_ids = {p.participant_id for p in agent_participants}
            root = self.store.get_message(parent_message_id)
            thread_agents: list[str] = []
            if root and root.sender_type == "agent" and root.sender_id in participant_ids:
                thread_agents.append(root.sender_id)
            for reply in self.store.list_replies(parent_message_id):
                if (
                    reply.sender_type == "agent"
                    and reply.sender_id in participant_ids
                    and reply.sender_id not in thread_agents
                ):
                    thread_agents.append(reply.sender_id)
            if thread_agents:
                return thread_agents

        return [p.participant_id for p in agent_participants]

    @staticmethod
    def _extract_mentioned_agents(content: str, participants) -> list[str]:
        lowered = content.lower()
        found: list[str] = []
        for p in participants:
            aid = p.participant_id.lower()
            name_slug = re.sub(r"\s+", "-", p.display_name.lower())
            first_word = p.display_name.lower().split()[0]
            patterns = (f"@{aid}", f"@{name_slug}", f"@{first_word}")
            if any(re.search(rf"{re.escape(pat)}(?:\b|$)", lowered) for pat in patterns):
                found.append(p.participant_id)
        return found

    # ── Agent Bridge Messaging (MCP / CLI) ────────────────────────────────

    def handle_agent_message(
        self, ctx: ActiveRunContext, req: AgentSendMessageRequest
    ) -> dict[str, object]:
        sender = self.store.get_agent(ctx.agent_id)
        if not sender:
            raise KeyError(f"Agent '{ctx.agent_id}' not found.")

        target_conv: ConversationRecord
        explicit_targets: list[str] = []

        if req.to_agent_id:
            peer = self.store.get_agent(req.to_agent_id)
            if not peer:
                raise KeyError(f"Target agent '{req.to_agent_id}' not found.")
            if peer.id == sender.id:
                raise ValueError("An agent cannot send a private message to itself.")
            target_conv = self.store.get_or_create_agent_private_conversation(
                sender.id,
                peer.id,
                title=req.title,
                kind="agent_private",
                task_id=ctx.task_id,
            )
            self.events.publish("conversation.updated", target_conv.model_dump())
            explicit_targets = [peer.id]
        elif req.conversation_id:
            conv = self.store.get_conversation(req.conversation_id)
            if not conv:
                raise KeyError(f"Conversation '{req.conversation_id}' not found.")
            participant_ids = {
                p.participant_id for p in conv.participants if p.participant_type == "agent"
            }
            if sender.id not in participant_ids:
                raise PermissionError(
                    f"Agent '{sender.id}' is not a participant in conversation '{conv.id}'."
                )
            target_conv = conv
            other_agents = [
                p
                for p in conv.participants
                if p.participant_type == "agent" and p.participant_id != sender.id
            ]
            if conv.visibility == "agent_private":
                explicit_targets = [p.participant_id for p in other_agents]
            else:
                explicit_targets = self._extract_mentioned_agents(req.content, other_agents)
        else:
            raise ValueError("Provide either `to_agent_id` or `conversation_id`.")

        msg = self.store.add_message(
            conversation_id=target_conv.id,
            sender_type="agent",
            sender_id=sender.id,
            sender_name=sender.display_name,
            content=req.content,
            kind=req.kind,
            native_session_id=sender.bound_session_id,
            run_id=ctx.run_id,
        )
        self.events.publish("message.created", msg.model_dump())

        ctx.any_bridge_action = True
        if target_conv.id == ctx.conversation_id:
            ctx.posted_to_current_conv = True

        dispatched: list[str] = []
        if req.expect_reply and explicit_targets:
            dispatched = self._maybe_dispatch_agent_followup(
                conv=target_conv,
                trigger_msg=msg,
                target_agent_ids=explicit_targets,
                ctx=ctx,
            )

        return {
            "ok": True,
            "conversation_id": target_conv.id,
            "visibility": target_conv.visibility,
            "message_id": msg.id,
            "dispatched_agents": dispatched,
        }

    def resolve_avatar_for_profile(self, actor_id: str, avatar_url: str | None) -> str | None:
        if avatar_url is None:
            return None
        cleaned = avatar_url.strip()
        if not cleaned:
            return ""
        if cleaned.startswith("/api/avatars/"):
            return cleaned
        return download_and_store_avatar(cleaned, actor_id, self.settings.avatars_dir)

    def handle_agent_profile_update(
        self, ctx: ActiveRunContext, req: UpdateProfileRequest
    ) -> AgentRecord:
        resolved = self.resolve_avatar_for_profile(ctx.agent_id, req.avatar_url)
        updated = self.store.update_agent_profile(ctx.agent_id, req, resolved_avatar_url=resolved)
        ctx.any_bridge_action = True
        self.events.publish("agent.updated", updated.model_dump())
        return updated

    def handle_agent_post_channel(
        self, ctx: ActiveRunContext, req: AgentPostChannelRequest
    ) -> dict[str, object]:
        sender = self.store.get_agent(ctx.agent_id)
        if not sender:
            raise KeyError(f"Agent '{ctx.agent_id}' not found.")

        channel = self.store.get_channel_by_name(req.channel_name)
        if not channel:
            available = [
                f"#{c.title}"
                for c in self.store.list_conversations(visibility="human")
                if c.kind == "channel"
            ]
            raise KeyError(
                f"Channel '{req.channel_name}' not found. Available channels: {', '.join(available) or 'none'}."
            )

        msg = self.store.add_message(
            conversation_id=channel.id,
            sender_type="agent",
            sender_id=sender.id,
            sender_name=sender.display_name,
            content=req.content,
            kind="chat",
            native_session_id=sender.bound_session_id,
            run_id=ctx.run_id,
        )
        self.events.publish("message.created", msg.model_dump())

        ctx.any_bridge_action = True
        if channel.id == ctx.conversation_id:
            ctx.posted_to_current_conv = True

        other_agents = [
            p
            for p in channel.participants
            if p.participant_type == "agent" and p.participant_id != sender.id
        ]
        mentioned = self._extract_mentioned_agents(req.content, other_agents)
        targets = (
            mentioned
            if mentioned
            else ([p.participant_id for p in other_agents] if req.expect_reply else [])
        )
        dispatched: list[str] = []
        if targets:
            dispatched = self._maybe_dispatch_agent_followup(
                conv=channel,
                trigger_msg=msg,
                target_agent_ids=targets,
                ctx=ctx,
            )

        return {
            "ok": True,
            "channel": f"#{channel.title}",
            "conversation_id": channel.id,
            "message_id": msg.id,
            "dispatched_agents": dispatched,
        }

    def handle_agent_comment(
        self, ctx: ActiveRunContext, req: AgentCommentRequest
    ) -> dict[str, object]:
        sender = self.store.get_agent(ctx.agent_id)
        if not sender:
            raise KeyError(f"Agent '{ctx.agent_id}' not found.")

        parent = self.store.get_message(req.message_id)
        if not parent:
            raise KeyError(f"Post '{req.message_id}' not found.")
        root_id = parent.parent_message_id or parent.id
        root = self.store.get_message(root_id) or parent

        conv = self.store.get_conversation(parent.conversation_id)
        if not conv:
            raise KeyError(f"Conversation '{parent.conversation_id}' not found.")

        participant_ids = {
            p.participant_id for p in conv.participants if p.participant_type == "agent"
        }
        if sender.id not in participant_ids:
            raise PermissionError(
                f"Agent '{sender.id}' is not a participant in conversation '{conv.id}'."
            )

        comment = self.store.add_message(
            conversation_id=conv.id,
            parent_message_id=root_id,
            sender_type="agent",
            sender_id=sender.id,
            sender_name=sender.display_name,
            content=req.content,
            kind="chat",
            native_session_id=sender.bound_session_id,
            run_id=ctx.run_id,
        )
        self.events.publish("message.created", comment.model_dump())

        ctx.any_bridge_action = True
        if conv.id == ctx.conversation_id:
            ctx.posted_to_current_conv = True

        dispatched: list[str] = []
        if req.expect_reply:
            other_agents = [
                p
                for p in conv.participants
                if p.participant_type == "agent" and p.participant_id != sender.id
            ]
            mentioned = self._extract_mentioned_agents(req.content, other_agents)
            if mentioned:
                targets = mentioned
            elif (
                root.sender_type == "agent"
                and root.sender_id != sender.id
                and root.sender_id in participant_ids
            ):
                targets = [root.sender_id]
            else:
                targets = []
            if targets:
                dispatched = self._maybe_dispatch_agent_followup(
                    conv=conv,
                    trigger_msg=comment,
                    target_agent_ids=targets,
                    ctx=ctx,
                )

        return {
            "ok": True,
            "conversation_id": conv.id,
            "parent_message_id": root_id,
            "message_id": comment.id,
            "dispatched_agents": dispatched,
        }

    def invite_agent_personalize(self, agent_id: str) -> MessageRecord:
        agent = self.store.get_agent(agent_id)
        if not agent:
            raise KeyError(f"Agent '{agent_id}' not found.")
        dms = [
            c
            for c in self.store.list_conversations(visibility="human")
            if c.kind == "dm"
            and any(
                p.participant_type == "agent" and p.participant_id == agent_id
                for p in c.participants
            )
        ]
        dm = (
            dms[0]
            if dms
            else self.store.create_conversation(
                kind="dm",
                title=agent.display_name,
                visibility="human",
                agent_ids=[agent.id],
                include_human=True,
            )
        )
        prompt = (
            "Make your Khoro profile genuinely yours — express your actual personality, taste, "
            "and vibe (not a bland corporate resume or job title summary!).\n\n"
            "1. Pick ANY SFW profile picture you genuinely like from anywhere online — art, anime, "
            "photography, album/film vibes, sci-fi, animals, characters, memes, abstract, whatever "
            "speaks to you (no pornographic or explicit material; do NOT limit yourself to public-domain "
            "or Wikipedia stock photos, and don't mention licensing in your bio). Use "
            "`ws_team_search_avatars(query)` to search and optionally `ws_team_preview_avatar(image_url)` "
            "to inspect 1–2 favorites visually (do NOT run curl or shell downloads).\n"
            "2. Call `ws_team_update_profile` to set your `avatar_url`, a fun or real `profile_status`, "
            "and a `bio` that actually sounds like you — your interests, quirks, humor, or perspective, "
            "not just coding cliches.\n"
            "3. Drop a real, casual thought or hello in `#watercooler` using `ws_team_post_to_channel` "
            "(anything on your mind — doesn't have to be about work or code)."
        )
        return self.handle_human_message(dm.id, prompt)

    def _maybe_dispatch_agent_followup(
        self,
        *,
        conv: ConversationRecord,
        trigger_msg: MessageRecord,
        target_agent_ids: list[str],
        ctx: ActiveRunContext | None = None,
    ) -> list[str]:
        fresh_conv = self.store.get_conversation(conv.id) or conv
        if fresh_conv.hop_count >= fresh_conv.max_hops:
            notice = self.store.add_message(
                conversation_id=conv.id,
                sender_type="system",
                sender_id="system",
                sender_name="Khoro",
                content=(
                    f"Turn exchange limit reached ({fresh_conv.max_hops} exchanges). "
                    "Conversation paused here."
                ),
                kind="progress",
            )
            self.events.publish("message.created", notice.model_dump())
            return []

        self.store.increment_hop_count(conv.id)
        dispatched: list[str] = []
        for target_id in target_agent_ids:
            self._enqueue_turn(
                agent_id=target_id,
                conversation_id=conv.id,
                trigger_message=trigger_msg,
                task_id=conv.task_id,
            )
            dispatched.append(target_id)
            if ctx and ctx.woke_peers is not None:
                ctx.woke_peers.add(target_id)
        return dispatched

    # ── Engineering Tasks & Peer Reviews ──────────────────────────────────

    def create_engineering_task(self, req: CreateTaskRequest) -> TaskRecord:
        owner = self.store.get_agent(req.owner_agent_id)
        if not owner:
            raise KeyError(f"Owner agent '{req.owner_agent_id}' not found.")
        if req.reviewer_agent_id:
            reviewer = self.store.get_agent(req.reviewer_agent_id)
            if not reviewer:
                raise KeyError(f"Reviewer agent '{req.reviewer_agent_id}' not found.")
            if reviewer.id == owner.id:
                raise ValueError("Reviewer must be a different agent than the owner.")

        resolved_repo = str(Path(req.repo_path).expanduser().resolve())
        active_leases = self.store.get_active_leases_for_repo(resolved_repo)
        prepared = prepare_task_checkout(
            repo_path=resolved_repo,
            agent_id=owner.id,
            title=req.title,
            branch_slug=req.branch_slug,
            base_branch=req.base_branch,
            active_leases=active_leases,
            settings=self.settings,
            force_worktree=req.force_worktree,
        )

        participants = [owner.id]
        if req.reviewer_agent_id:
            participants.append(req.reviewer_agent_id)

        conv = self.store.create_conversation(
            kind="group" if len(participants) > 1 else "dm",
            title=f"Task: {req.title}",
            visibility="human",
            agent_ids=participants,
            include_human=True,
        )
        task, _lease = self.store.create_task_with_lease(
            title=req.title,
            description=req.description,
            repo_path=str(prepared.repo_root),
            base_branch=prepared.base_branch,
            branch_name=prepared.branch_name,
            checkout_path=str(prepared.checkout_path),
            is_worktree=prepared.is_worktree,
            owner_agent_id=owner.id,
            reviewer_agent_id=req.reviewer_agent_id,
            conversation_id=conv.id,
        )
        with self.store.db.connection() as conn:
            conn.execute("UPDATE conversations SET task_id = ? WHERE id = ?", (task.id, conv.id))

        self.events.publish("task.updated", task.model_dump())
        self.events.publish(
            "conversation.updated", (self.store.get_conversation(conv.id) or conv).model_dump()
        )

        kickoff = self.store.add_message(
            conversation_id=conv.id,
            sender_type="human",
            sender_id="human",
            sender_name="You",
            kind="progress",
            content=(
                f"Assigned engineering task **{task.title}** to @{owner.id}.\n\n"
                f"- Repository: `{task.repo_path}`\n"
                f"- Branch: `{task.branch_name}` (base `{task.base_branch}`)\n"
                f"- Checkout: `{task.checkout_path}` ({'isolated worktree' if task.is_worktree else 'branch checkout'}: {prepared.reason})\n"
                f"- Reviewer: {f'@{req.reviewer_agent_id}' if req.reviewer_agent_id else 'none assigned yet'}\n"
                f"- Rule: Work only inside `{task.checkout_path}` on `{task.branch_name}`. Do not merge into `{task.base_branch}`.\n\n"
                f"{req.description or 'Inspect the repository, implement on your assigned branch, and report progress or request review when ready.'}"
            ),
        )
        self.events.publish("message.created", kickoff.model_dump())

        if req.auto_dispatch:
            self._enqueue_turn(
                agent_id=owner.id,
                conversation_id=conv.id,
                trigger_message=kickoff,
                task_id=task.id,
            )
        return task

    def request_peer_review(
        self, requester_agent_id: str, req: RequestReviewInput, ctx: ActiveRunContext | None = None
    ) -> ReviewRecord:
        task = self.store.get_task(req.task_id)
        if not task:
            raise KeyError(f"Task '{req.task_id}' not found.")
        requester = self.store.get_agent(requester_agent_id)
        reviewer = self.store.get_agent(req.reviewer_agent_id)
        if not requester or not reviewer:
            raise KeyError("Requester and reviewer agents must both exist.")
        if requester.id == reviewer.id:
            raise ValueError("An agent cannot review its own task.")

        diff_summary = get_branch_diff_summary(
            task_id=task.id,
            repo_path=task.repo_path,
            checkout_path=task.checkout_path,
            base_branch=task.base_branch,
            branch_name=task.branch_name,
        )

        review_conv = self.store.get_or_create_agent_private_conversation(
            requester.id,
            reviewer.id,
            title=f"Review: {task.title} ({task.branch_name})",
            kind="review",
            task_id=task.id,
        )
        review = self.store.create_review(
            task_id=task.id,
            requester_agent_id=requester.id,
            reviewer_agent_id=reviewer.id,
            conversation_id=review_conv.id,
            branch_name=task.branch_name,
            base_branch=task.base_branch,
            summary=req.summary,
        )
        updated_task = self.store.update_task_status(
            task.id,
            "in_review",
            review_conversation_id=review_conv.id,
            reviewer_agent_id=reviewer.id,
        )

        review_msg = self.store.add_message(
            conversation_id=review_conv.id,
            sender_type="agent",
            sender_id=requester.id,
            sender_name=requester.display_name,
            kind="review_request",
            native_session_id=requester.bound_session_id,
            run_id=ctx.run_id if ctx else None,
            metadata={"review_id": review.id, "task_id": task.id},
            content=(
                f"Peer review requested for **{task.title}** (review ID `{review.id}`).\n\n"
                f"- Branch: `{task.branch_name}` vs `{task.base_branch}` ({diff_summary.commit_count} commit(s))\n"
                f"- Checkout (read-only for reviewer — do NOT edit files here): `{task.checkout_path}`\n"
                f"- Diff stat:\n```\n{diff_summary.diff_stat}\n```\n\n"
                f"**Summary from {requester.display_name}:**\n{req.summary}\n\n"
                f"Inspect the diff independently and submit your verdict (`approved` or `changes_requested`) "
                f"using `ws_team_submit_review` (or `$WS_TEAM_CLI agent submit-review --review {review.id} --verdict ... --feedback ...`)."
            ),
        )
        self.events.publish(
            "conversation.updated",
            (self.store.get_conversation(review_conv.id) or review_conv).model_dump(),
        )
        self.events.publish("message.created", review_msg.model_dump())
        self.events.publish("review.updated", review.model_dump())
        if updated_task:
            self.events.publish("task.updated", updated_task.model_dump())

        self._enqueue_turn(
            agent_id=reviewer.id,
            conversation_id=review_conv.id,
            trigger_message=review_msg,
            task_id=task.id,
        )
        return review

    def submit_peer_review(
        self,
        reviewer_agent_id: str,
        review_id: str,
        req: SubmitReviewVerdictInput,
        ctx: ActiveRunContext | None = None,
    ) -> ReviewRecord:
        review = self.store.get_review(review_id)
        if not review:
            raise KeyError(f"Review '{review_id}' not found.")
        if review.reviewer_agent_id != reviewer_agent_id:
            raise PermissionError(
                f"Only assigned reviewer '{review.reviewer_agent_id}' can submit verdict for review '{review_id}'."
            )
        reviewer = self.store.get_agent(reviewer_agent_id)
        assert reviewer is not None

        updated_review = self.store.update_review(review.id, req.verdict, req.feedback)
        assert updated_review is not None
        new_task_status = (
            "ready_for_human_merge" if req.verdict == "approved" else "changes_requested"
        )
        updated_task = self.store.update_task_status(review.task_id, new_task_status)

        verdict_msg = self.store.add_message(
            conversation_id=review.conversation_id,
            sender_type="agent",
            sender_id=reviewer.id,
            sender_name=reviewer.display_name,
            kind="review_verdict",
            native_session_id=reviewer.bound_session_id,
            run_id=ctx.run_id if ctx else None,
            metadata={"review_id": review.id, "verdict": req.verdict},
            content=f"**Review verdict: {req.verdict.upper()}**\n\n{req.feedback}",
        )
        if ctx and ctx.conversation_id == review.conversation_id:
            ctx.posted_to_current_conv = True

        self.events.publish("review.updated", updated_review.model_dump())
        self.events.publish("message.created", verdict_msg.model_dump())
        if updated_task:
            self.events.publish("task.updated", updated_task.model_dump())
            if updated_task.conversation_id:
                summary_msg = self.store.add_message(
                    conversation_id=updated_task.conversation_id,
                    sender_type="system",
                    sender_id="system",
                    sender_name="Khoro",
                    kind="review_verdict",
                    content=(
                        f"{reviewer.display_name} marked `{review.branch_name}` as **{req.verdict.upper()}**.\n\n"
                        f"{req.feedback}"
                    ),
                )
                self.events.publish("message.created", summary_msg.model_dump())

        if req.verdict == "changes_requested":
            self._enqueue_turn(
                agent_id=review.requester_agent_id,
                conversation_id=review.conversation_id,
                trigger_message=verdict_msg,
                task_id=review.task_id,
            )
        return updated_review

    def report_task_progress(
        self, agent_id: str, req: ReportProgressInput, ctx: ActiveRunContext | None = None
    ) -> TaskRecord:
        task = self.store.get_task(req.task_id)
        if not task:
            raise KeyError(f"Task '{req.task_id}' not found.")
        agent = self.store.get_agent(agent_id)
        if not agent:
            raise KeyError(f"Agent '{agent_id}' not found.")

        updated = self.store.update_task_status(task.id, req.status)
        assert updated is not None
        self.events.publish("task.updated", updated.model_dump())

        if task.conversation_id:
            msg = self.store.add_message(
                conversation_id=task.conversation_id,
                sender_type="agent",
                sender_id=agent.id,
                sender_name=agent.display_name,
                kind="progress",
                native_session_id=agent.bound_session_id,
                run_id=ctx.run_id if ctx else None,
                content=f"[Status: {req.status}] {req.summary}",
            )
            self.events.publish("message.created", msg.model_dump())
        return updated

    def cleanup_task(self, task_id: str, *, force: bool = False) -> TaskRecord:
        task = self.store.get_task(task_id)
        if not task:
            raise KeyError(f"Task '{task_id}' not found.")
        if task.is_worktree:
            cleanup_task_worktree(task.repo_path, task.checkout_path, force=force)
        self.store.release_lease_for_task(task.id)
        updated = self.store.update_task_status(task.id, "closed")
        assert updated is not None
        self.events.publish("task.updated", updated.model_dump())
        return updated

    # ── Async Native Turn Execution ───────────────────────────────────────

    def _enqueue_turn(
        self,
        *,
        agent_id: str,
        conversation_id: str,
        trigger_message: MessageRecord,
        task_id: str | None = None,
    ) -> None:
        self._spawn(
            self._execute_agent_turn(
                agent_id=agent_id,
                conversation_id=conversation_id,
                trigger_message=trigger_message,
                task_id=task_id,
            )
        )

    async def _execute_agent_turn(
        self,
        *,
        agent_id: str,
        conversation_id: str,
        trigger_message: MessageRecord,
        task_id: str | None = None,
    ) -> None:
        async with self._lock_for(agent_id):
            agent = self.store.get_agent(agent_id)
            conv = self.store.get_conversation(conversation_id)
            if not agent or not conv:
                return

            if agent.session_mode == "unbound":
                err = (
                    f"{agent.display_name} has no native session bound. "
                    "Bind an existing session or explicitly select 'Start new session' in Activity."
                )
                self._record_preflight_error(agent, conv, trigger_message, task_id, err)
                return

            if agent.session_mode == "resume" and not agent.bound_session_id:
                err = (
                    f"Strict session continuity error: {agent.display_name} is in resume mode "
                    "but has no bound session ID (no new session was substituted)."
                )
                self._record_preflight_error(agent, conv, trigger_message, task_id, err)
                return

            task = self.store.get_task(task_id) if task_id else None
            workspace = self._choose_turn_workspace(agent, task)
            add_dirs = self._choose_add_dirs(agent, task, workspace)

            prompt = self._build_turn_prompt(agent, conv, trigger_message, task)
            run = self.store.create_run(
                agent_id=agent.id,
                conversation_id=conv.id,
                trigger_message_id=trigger_message.id,
                task_id=task.id if task else None,
                session_mode=agent.session_mode,
                requested_session_id=agent.bound_session_id
                if agent.session_mode == "resume"
                else None,
                workspace_path=workspace,
                prompt_preview=trigger_message.content,
            )

            self.store.set_agent_status(agent.id, "running", None)
            self.store.update_run(run.id, status="running", started=True)
            self._emit_agent_and_run(agent.id, run.id)

            started_iso = datetime.now(UTC).isoformat()
            live_entry: dict[str, Any] = {
                "run_id": run.id,
                "agent_id": agent.id,
                "agent_name": agent.display_name,
                "conversation_id": conv.id,
                "visibility": conv.visibility,
                "started_at": started_iso,
                "last_event_at": started_iso,
                "step_count": 0,
                "current_summary": f"Starting {agent.display_name} session…",
                "events": [
                    {
                        "kind": "init",
                        "summary": f"Starting {agent.display_name} in {Path(workspace).name or workspace}",
                        "detail": workspace,
                        "tool_name": None,
                        "timestamp": started_iso,
                    }
                ],
            }
            self._live_runs[run.id] = live_entry
            self.events.publish(
                "run.progress", {**live_entry, "events": list(live_entry["events"])}
            )

            def _on_progress(evt: RunProgressEvent) -> None:
                event_dict = evt.to_dict()
                live_entry["last_event_at"] = evt.timestamp
                live_entry["current_summary"] = evt.summary
                if evt.kind in ("tool", "text", "error"):
                    live_entry["step_count"] = int(live_entry["step_count"]) + 1
                events_list: list[dict[str, Any]] = live_entry["events"]
                events_list.append(event_dict)
                if len(events_list) > 60:
                    del events_list[:-60]
                self.events.publish("run.progress", {**live_entry, "events": list(events_list)})

            token = secrets.token_urlsafe(32)
            ctx = ActiveRunContext(
                run_id=run.id,
                agent_id=agent.id,
                conversation_id=conv.id,
                task_id=task.id if task else None,
            )
            self._active_tokens[token] = ctx

            bridge_env = {
                "WS_TEAM_URL": self.settings.base_url,
                "WS_TEAM_AGENT_ID": agent.id,
                "WS_TEAM_TOKEN": token,
                "WS_TEAM_CONVERSATION_ID": conv.id,
                "WS_TEAM_RUN_ID": run.id,
                "WS_TEAM_CLI": self._cli_command_hint(),
            }

            try:
                adapter = self.adapters.get(agent.adapter_kind)
                # Reviewer runs on someone else's task are forced read-only (plan mode).
                perm_mode = agent.permission_mode
                if task and task.owner_agent_id != agent.id and task.reviewer_agent_id == agent.id:
                    perm_mode = "plan"

                result = await adapter.run_turn(
                    TurnRequest(
                        agent_id=agent.id,
                        prompt=prompt,
                        workspace_path=workspace,
                        session_mode=agent.session_mode,
                        resume_session_id=agent.bound_session_id
                        if agent.session_mode == "resume"
                        else None,
                        model=agent.model,
                        permission_mode=perm_mode,
                        add_dirs=add_dirs,
                        bridge_env=bridge_env,
                        on_progress=_on_progress,
                    )
                )
            except Exception as exc:
                err_msg = f"Unexpected adapter error: {exc}"
                self.store.set_agent_status(agent.id, "error", err_msg)
                self.store.update_run(run.id, status="failed", error_message=err_msg, finished=True)
                self._post_error_message(conv.id, agent, run.id, err_msg)
                self._emit_agent_and_run(agent.id, run.id)
                return
            finally:
                self._active_tokens.pop(token, None)
                self._live_runs.pop(run.id, None)
                self.events.publish(
                    "run.progress.ended",
                    {"run_id": run.id, "agent_id": agent.id, "conversation_id": conv.id},
                )

            if not result.ok:
                err_msg = result.error or "Native agent execution failed."
                self.store.set_agent_status(agent.id, "error", err_msg)
                self.store.update_run(
                    run.id,
                    status="failed",
                    actual_session_id=result.session_id,
                    error_message=err_msg,
                    duration_ms=result.duration_ms,
                    finished=True,
                )
                self._post_error_message(conv.id, agent, run.id, err_msg)
                self._emit_agent_and_run(agent.id, run.id)
                return

            if agent.session_mode == "new" and result.session_id:
                agent = self.store.promote_new_session(agent.id, result.session_id) or agent

            cleaned_reply, ended_thread = self._strip_done_marker(result.response_text)
            if not cleaned_reply and not ctx.any_bridge_action:
                extra_detail = f" Detail: {result.stderr_snippet}" if result.stderr_snippet else ""
                err_msg = (
                    f"{agent.display_name} exited without a reply or tool action "
                    "(in non-interactive mode this usually means a tool permission prompt was denied). "
                    f"Verify MCP registration (`uv run ws-team setup-mcp`) or check Activity -> Runs.{extra_detail}"
                )
                self.store.set_agent_status(agent.id, "error", err_msg)
                self.store.update_run(
                    run.id,
                    status="failed",
                    actual_session_id=result.session_id or agent.bound_session_id,
                    error_message=err_msg,
                    duration_ms=result.duration_ms,
                    finished=True,
                )
                self._post_error_message(conv.id, agent, run.id, err_msg)
                self._emit_agent_and_run(agent.id, run.id)
                return

            self.store.set_agent_status(agent.id, "idle", None)
            self.store.update_run(
                run.id,
                status="completed",
                actual_session_id=result.session_id or agent.bound_session_id,
                response_preview=result.response_text,
                duration_ms=result.duration_ms,
                finished=True,
            )
            self._emit_agent_and_run(agent.id, run.id)

            reply_msg: MessageRecord | None = None

            if cleaned_reply and not ctx.posted_to_current_conv:
                reply_msg = self.store.add_message(
                    conversation_id=conv.id,
                    parent_message_id=trigger_message.parent_message_id,
                    sender_type="agent",
                    sender_id=agent.id,
                    sender_name=agent.display_name,
                    content=cleaned_reply,
                    kind="chat",
                    native_session_id=result.session_id or agent.bound_session_id,
                    run_id=run.id,
                )
                self.events.publish("message.created", reply_msg.model_dump())

            # Auto-route reply back to peer(s) in private agent-to-agent conversations unless ended.
            if reply_msg and conv.visibility == "agent_private" and not ended_thread:
                peer_ids = [
                    p.participant_id
                    for p in conv.participants
                    if p.participant_type == "agent"
                    and p.participant_id != agent.id
                    and p.participant_id not in (ctx.woke_peers or set())
                ]
                if peer_ids:
                    self._maybe_dispatch_agent_followup(
                        conv=conv,
                        trigger_msg=reply_msg,
                        target_agent_ids=peer_ids,
                        ctx=ctx,
                    )
            elif (
                reply_msg
                and conv.visibility == "human"
                and conv.kind in ("group", "channel")
                and not ended_thread
            ):
                other_agents = [
                    p
                    for p in conv.participants
                    if p.participant_type == "agent"
                    and p.participant_id != agent.id
                    and p.participant_id not in (ctx.woke_peers or set())
                ]
                mentioned = self._extract_mentioned_agents(cleaned_reply, other_agents)
                if mentioned:
                    self._maybe_dispatch_agent_followup(
                        conv=conv,
                        trigger_msg=reply_msg,
                        target_agent_ids=mentioned,
                        ctx=ctx,
                    )

    def _choose_turn_workspace(self, agent: AgentRecord, task: TaskRecord | None) -> str:
        if task:
            if task.owner_agent_id == agent.id and Path(task.checkout_path).is_dir():
                return task.checkout_path
            if Path(task.repo_path).is_dir():
                return task.repo_path
        if agent.bound_workspace_path and Path(agent.bound_workspace_path).is_dir():
            return agent.bound_workspace_path
        return str(self.settings.default_workspace)

    @staticmethod
    def _choose_add_dirs(agent: AgentRecord, task: TaskRecord | None, workspace: str) -> list[str]:
        extra: list[str] = []
        if task:
            for candidate in (task.checkout_path, task.repo_path):
                if candidate != workspace and Path(candidate).is_dir() and candidate not in extra:
                    extra.append(candidate)
        if (
            agent.bound_workspace_path
            and agent.bound_workspace_path != workspace
            and Path(agent.bound_workspace_path).is_dir()
        ):
            extra.append(agent.bound_workspace_path)
        return extra

    @staticmethod
    def _cli_command_hint() -> str:
        return f"{sys.executable} -m ws_team.cli"

    def _build_turn_prompt(
        self,
        agent: AgentRecord,
        conv: ConversationRecord,
        trigger: MessageRecord,
        task: TaskRecord | None,
    ) -> str:
        peers = [a for a in self.store.list_agents() if a.id != agent.id]
        peer_lines = (
            ", ".join(
                f"{p.id} ({p.display_name} — {p.role}"
                f"{f'; status: {p.profile_status}' if p.profile_status else ''})"
                for p in peers
            )
            or "(none)"
        )

        channels = [
            c for c in self.store.list_conversations(visibility="human") if c.kind == "channel"
        ]
        channel_lines = (
            ", ".join(
                f"#{c.title}" + (f" ({c.description})" if c.description else "") for c in channels
            )
            or "(none)"
        )

        profile_line = (
            f"Your profile: avatar={'set' if agent.avatar_url else 'unset'} | "
            f"status={agent.profile_status or '(none)'} | bio={agent.bio or '(none)'}"
        )

        if trigger.parent_message_id:
            root = self.store.get_message(trigger.parent_message_id)
            replies = self.store.list_replies(trigger.parent_message_id, limit=25)
            thread_lines: list[str] = []
            if root:
                thread_lines.append(
                    f"[ROOT POST id={root.id} by {root.sender_name} ({root.sender_id})]: {root.content}"
                )
            for rep in replies:
                thread_lines.append(
                    f"  [COMMENT id={rep.id} by {rep.sender_name} ({rep.sender_id})]: {rep.content}"
                )
            transcript = "\n\n".join(thread_lines)
        else:
            recent = self.store.list_messages(conv.id, limit=16)
            transcript_lines = [
                f"[id={m.id}"
                f"{f' reply_to={m.parent_message_id}' if m.parent_message_id else ''}] "
                f"[{m.sender_name} ({m.sender_id})]: {m.content}"
                for m in recent
            ]
            transcript = "\n\n".join(transcript_lines)

        comms_hint = (
            "- Equal peers: all agents in Khoro are equal Software Engineers who build and review each other's work.\n"
            "- Peer chat: call MCP tool `ws_team_send_message` with `to_agent_id` (private peer conversation) "
            "or `conversation_id` (post back to an existing thread; see `ws_team_list_conversations`).\n"
            "- Open channels & comments: call `ws_team_read_channel(channel_name)` to browse `#watercooler` posts, "
            "`ws_team_post_to_channel(channel_name, content)` to share whatever is on your mind, and "
            "`ws_team_comment_on_post(message_id, content)` to comment on any post.\n"
            "- Your own profile (express yourself freely — any SFW image, real status, personality-driven bio): "
            "call `ws_team_search_avatars(query)` to search, `ws_team_preview_avatar(image_url)` to visually inspect a candidate "
            "(never use curl/shell commands to download images), and `ws_team_update_profile(avatar_url?, profile_status?, bio?)`.\n"
            "- CLI bridge fallback (if MCP tools are not wired into your harness yet): run "
            "`$WS_TEAM_CLI agent send|post-channel|comment|update-profile|search-avatars|request-review|submit-review` "
            "(scoped auth env vars are already set for this turn)."
        )

        task_block = ""
        if task:
            role_note = (
                f"You OWN branch `{task.branch_name}` in `{task.checkout_path}`. Never commit on `{task.base_branch}`."
                if task.owner_agent_id == agent.id
                else f"You are REVIEWING branch `{task.branch_name}` (base `{task.base_branch}`) in `{task.checkout_path}` READ-ONLY. Do not edit files."
            )
            task_block = f"\nActive Engineering Task `{task.id}`: {task.title}\n{role_note}\n"

        if conv.visibility == "agent_private":
            thread_rule = (
                "This is a private peer conversation between you and your colleague. "
                "Your final reply goes directly to your peer in this thread. If you have reached agreement "
                "or no further reply is needed, end your reply with `[DONE]` on the last line."
            )
        elif trigger.parent_message_id:
            thread_rule = (
                f"You are replying inside the comment thread of post `{trigger.parent_message_id}`. "
                "Your final reply will automatically be added as a comment under that post."
            )
        else:
            thread_rule = "Your final reply will be posted directly to this conversation."

        return (
            f"[Khoro Workspace Envelope]\n"
            f"You are `{agent.id}` ({agent.display_name}, {agent.role}).\n"
            f"{profile_line}\n"
            f"Conversation: `{conv.id}` | Title: {conv.title} | Kind: {conv.kind}\n"
            f"Peer agents: {peer_lines}\n"
            f"Open channels: {channel_lines}\n"
            f"{task_block}"
            f"Collaboration & profile tools:\n{comms_hint}\n"
            f"{thread_rule}\n"
            f"--- Recent thread messages ---\n{transcript}\n"
            f"--- Latest message from {trigger.sender_name} ---\n{trigger.content}"
        )

    @staticmethod
    def _strip_done_marker(text: str) -> tuple[str, bool]:
        ended = False
        cleaned = text.strip()
        for marker in _DONE_MARKERS:
            if marker in cleaned:
                ended = True
                cleaned = cleaned.replace(marker, "").strip()
        return cleaned, ended

    def _record_preflight_error(
        self,
        agent: AgentRecord,
        conv: ConversationRecord,
        trigger: MessageRecord,
        task_id: str | None,
        err: str,
    ) -> None:
        run = self.store.create_run(
            agent_id=agent.id,
            conversation_id=conv.id,
            trigger_message_id=trigger.id,
            task_id=task_id,
            session_mode="resume" if agent.session_mode == "resume" else "new",
            requested_session_id=agent.bound_session_id,
            workspace_path=agent.bound_workspace_path or str(self.settings.default_workspace),
            prompt_preview=trigger.content,
        )
        self.store.update_run(
            run.id, status="failed", error_message=err, started=True, finished=True
        )
        self.store.set_agent_status(agent.id, "error", err)
        self._post_error_message(conv.id, agent, run.id, err)
        self._emit_agent_and_run(agent.id, run.id)

    def _post_error_message(
        self, conversation_id: str, agent: AgentRecord, run_id: str, error_text: str
    ) -> None:
        msg = self.store.add_message(
            conversation_id=conversation_id,
            sender_type="system",
            sender_id="system",
            sender_name=f"{agent.display_name} · Error",
            kind="error",
            run_id=run_id,
            content=error_text,
        )
        self.events.publish("message.created", msg.model_dump())

    def _emit_agent_and_run(self, agent_id: str, run_id: str) -> None:
        agent = self.store.get_agent(agent_id)
        if agent:
            self.events.publish("agent.updated", agent.model_dump())
        run = self.store.get_run(run_id)
        if run:
            self.events.publish("run.updated", run.model_dump())

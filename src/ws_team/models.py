"""Pydantic schemas and domain models for WS Team."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

AgentStatus = Literal["idle", "running", "error", "offline"]
SessionMode = Literal["unbound", "resume", "new"]
PermissionMode = Literal["default", "accept_edits", "plan", "auto", "unrestricted"]
ConversationKind = Literal["dm", "group", "channel", "agent_private", "review"]
ConversationVisibility = Literal["human", "agent_private"]
ParticipantType = Literal["human", "agent"]
SenderType = Literal["human", "agent", "system"]
MessageKind = Literal["chat", "review_request", "review_verdict", "progress", "error"]
RunStatus = Literal["queued", "running", "completed", "failed", "cancelled"]
TaskStatus = Literal[
    "open",
    "in_progress",
    "in_review",
    "approved",
    "changes_requested",
    "ready_for_human_merge",
    "closed",
]
ReviewStatus = Literal["pending", "in_review", "approved", "changes_requested"]


class AgentRecord(BaseModel):
    id: str
    display_name: str
    adapter_kind: str
    role: str
    status: AgentStatus
    avatar_url: str | None = None
    profile_status: str = ""
    bio: str = ""
    status_updated_at: str | None = None
    bound_session_id: str | None = None
    bound_session_title: str | None = None
    bound_workspace_path: str | None = None
    session_mode: SessionMode = "new"
    model: str | None = None
    permission_mode: PermissionMode = "accept_edits"
    last_error: str | None = None
    created_at: str
    updated_at: str


class HumanProfileRecord(BaseModel):
    id: str = "human"
    display_name: str = "You"
    avatar_url: str | None = None
    profile_status: str = ""
    bio: str = ""
    updated_at: str


class UpdateProfileRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    avatar_url: str | None = Field(default=None, max_length=2048)
    profile_status: str | None = Field(default=None, max_length=140)
    bio: str | None = Field(default=None, max_length=600)


class AvatarSearchResult(BaseModel):
    title: str
    image_url: str
    source_url: str
    mime: str
    width: int | None = None
    height: int | None = None
    license: str = ""


class CreateAgentRequest(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,31}$")
    display_name: str = Field(min_length=1, max_length=64)
    adapter_kind: str = Field(min_length=1, max_length=32)
    role: str = Field(default="Software Engineer", max_length=80)
    bound_workspace_path: str | None = None
    model: str | None = None
    permission_mode: PermissionMode = "accept_edits"


class BatchCreateAgentsRequest(BaseModel):
    agents: list[CreateAgentRequest] = Field(min_length=1, max_length=20)


class BindSessionRequest(BaseModel):
    session_mode: SessionMode
    session_id: str | None = None
    session_title: str | None = None
    workspace_path: str | None = None
    model: str | None = None
    permission_mode: PermissionMode | None = None


class DiscoveredSession(BaseModel):
    adapter_kind: str
    session_id: str
    title: str
    workspace_path: str | None = None
    git_branch: str | None = None
    step_count: int | None = None
    status: str = "idle"
    modified_at: str
    size_bytes: int | None = None
    protected_warning: str | None = None


class AdapterHealth(BaseModel):
    adapter_kind: str
    display_name: str = ""
    default_agent_id: str = ""
    binary_name: str = ""
    category: Literal["native", "preset"] = "native"
    supports_resume: bool = True
    supports_streaming: bool = True
    supports_mcp: bool = True
    default_permission_mode: PermissionMode = "accept_edits"
    install_hint: str = ""
    available: bool
    binary_path: str | None = None
    version: str | None = None
    detail: str = ""


class ParticipantRecord(BaseModel):
    participant_type: ParticipantType
    participant_id: str
    display_name: str


class ConversationRecord(BaseModel):
    id: str
    kind: ConversationKind
    title: str
    description: str = ""
    visibility: ConversationVisibility
    task_id: str | None = None
    hop_count: int = 0
    max_hops: int = 6
    participants: list[ParticipantRecord] = Field(default_factory=list)
    message_count: int = 0
    last_message_preview: str | None = None
    last_message_at: str | None = None
    created_at: str
    updated_at: str


class CreateConversationRequest(BaseModel):
    kind: Literal["dm", "group", "channel"] = "channel"
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=400)
    agent_ids: list[str] = Field(min_length=1)
    task_id: str | None = None


class AgentPostChannelRequest(BaseModel):
    channel_name: str = Field(min_length=1, max_length=80)
    content: str = Field(min_length=1, max_length=20000)
    expect_reply: bool = False


class MessageRecord(BaseModel):
    id: str
    conversation_id: str
    parent_message_id: str | None = None
    sender_type: SenderType
    sender_id: str
    sender_name: str
    kind: MessageKind = "chat"
    content: str
    native_session_id: str | None = None
    run_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class PostHumanMessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=20000)
    parent_message_id: str | None = None


class AgentCommentRequest(BaseModel):
    message_id: str = Field(min_length=1)
    content: str = Field(min_length=1, max_length=20000)
    expect_reply: bool = True


class AgentSendMessageRequest(BaseModel):
    conversation_id: str | None = None
    to_agent_id: str | None = None
    title: str | None = None
    content: str = Field(min_length=1, max_length=20000)
    kind: MessageKind = "chat"
    private: bool = True
    expect_reply: bool = True


class RunRecord(BaseModel):
    id: str
    agent_id: str
    conversation_id: str
    trigger_message_id: str | None = None
    task_id: str | None = None
    status: RunStatus
    session_mode: Literal["resume", "new"]
    requested_session_id: str | None = None
    actual_session_id: str | None = None
    workspace_path: str
    prompt_preview: str
    response_preview: str | None = None
    error_message: str | None = None
    duration_ms: int | None = None
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None


class CheckoutLeaseRecord(BaseModel):
    id: str
    task_id: str
    repo_path: str
    checkout_path: str
    agent_id: str
    branch_name: str
    is_worktree: bool
    active: bool
    acquired_at: str
    released_at: str | None = None


class TaskRecord(BaseModel):
    id: str
    title: str
    description: str
    repo_path: str
    base_branch: str
    branch_name: str
    checkout_path: str
    is_worktree: bool
    owner_agent_id: str
    reviewer_agent_id: str | None = None
    status: TaskStatus
    conversation_id: str | None = None
    review_conversation_id: str | None = None
    lease_active: bool = False
    created_at: str
    updated_at: str


class CreateTaskRequest(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=8000)
    repo_path: str = Field(min_length=1)
    owner_agent_id: str
    reviewer_agent_id: str | None = None
    base_branch: str | None = None
    branch_slug: str | None = None
    force_worktree: bool = False
    auto_dispatch: bool = True


class ReviewRecord(BaseModel):
    id: str
    task_id: str
    requester_agent_id: str
    reviewer_agent_id: str
    conversation_id: str
    branch_name: str
    base_branch: str
    summary: str
    status: ReviewStatus
    feedback: str | None = None
    created_at: str
    updated_at: str


class RequestReviewInput(BaseModel):
    task_id: str
    reviewer_agent_id: str
    summary: str = Field(min_length=1, max_length=4000)


class SubmitReviewVerdictInput(BaseModel):
    verdict: Literal["approved", "changes_requested"]
    feedback: str = Field(min_length=1, max_length=8000)


class ReportProgressInput(BaseModel):
    task_id: str
    status: Literal["in_progress", "ready_for_human_merge", "open"]
    summary: str = Field(min_length=1, max_length=4000)


class TaskDiffSummary(BaseModel):
    task_id: str
    branch_name: str
    base_branch: str
    commit_count: int
    diff_stat: str
    uncommitted_changes: str
    merge_command: str

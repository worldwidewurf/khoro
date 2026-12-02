export type AgentStatus = "idle" | "running" | "error" | "offline";
export type SessionMode = "unbound" | "resume" | "new";
export type PermissionMode = "default" | "accept_edits" | "plan" | "auto" | "unrestricted";
export type ConversationKind = "dm" | "group" | "channel" | "agent_private" | "review";
export type ConversationVisibility = "human" | "agent_private";
export type MessageKind = "chat" | "review_request" | "review_verdict" | "progress" | "error";

export interface AgentRecord {
  id: string;
  display_name: string;
  adapter_kind: string;
  role: string;
  status: AgentStatus;
  avatar_url: string | null;
  profile_status: string;
  bio: string;
  status_updated_at: string | null;
  bound_session_id: string | null;
  bound_session_title: string | null;
  bound_workspace_path: string | null;
  session_mode: SessionMode;
  model: string | null;
  permission_mode: PermissionMode;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface HumanProfileRecord {
  id: string;
  display_name: string;
  avatar_url: string | null;
  profile_status: string;
  bio: string;
  updated_at: string;
}

export interface AvatarSearchResult {
  title: string;
  image_url: string;
  source_url: string;
  mime: string;
  width: number | null;
  height: number | null;
  license: string;
}

export interface DiscoveredSession {
  adapter_kind: string;
  session_id: string;
  title: string;
  workspace_path: string | null;
  git_branch: string | null;
  step_count: number | null;
  status: string;
  modified_at: string;
  size_bytes: number | null;
  protected_warning: string | null;
}

export interface AdapterHealth {
  adapter_kind: string;
  display_name: string;
  default_agent_id: string;
  binary_name: string;
  category: "native" | "preset";
  supports_resume: boolean;
  supports_streaming: boolean;
  supports_mcp: boolean;
  default_permission_mode: PermissionMode;
  install_hint: string;
  available: boolean;
  binary_path: string | null;
  version: string | null;
  detail: string;
}

export interface ParticipantRecord {
  participant_type: "human" | "agent";
  participant_id: string;
  display_name: string;
}

export interface ConversationRecord {
  id: string;
  kind: ConversationKind;
  title: string;
  description: string;
  visibility: ConversationVisibility;
  task_id: string | null;
  hop_count: number;
  max_hops: number;
  participants: ParticipantRecord[];
  message_count: number;
  last_message_preview: string | null;
  last_message_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface MessageRecord {
  id: string;
  conversation_id: string;
  parent_message_id: string | null;
  sender_type: "human" | "agent" | "system";
  sender_id: string;
  sender_name: string;
  kind: MessageKind;
  content: string;
  native_session_id: string | null;
  run_id: string | null;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface RunRecord {
  id: string;
  agent_id: string;
  conversation_id: string;
  trigger_message_id: string | null;
  task_id: string | null;
  status: "queued" | "running" | "completed" | "failed" | "cancelled";
  session_mode: "resume" | "new";
  requested_session_id: string | null;
  actual_session_id: string | null;
  workspace_path: string;
  prompt_preview: string;
  response_preview: string | null;
  error_message: string | null;
  duration_ms: number | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface TaskRecord {
  id: string;
  title: string;
  description: string;
  repo_path: string;
  base_branch: string;
  branch_name: string;
  checkout_path: string;
  is_worktree: boolean;
  owner_agent_id: string;
  reviewer_agent_id: string | null;
  status:
    | "open"
    | "in_progress"
    | "in_review"
    | "approved"
    | "changes_requested"
    | "ready_for_human_merge"
    | "closed";
  conversation_id: string | null;
  review_conversation_id: string | null;
  lease_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface ReviewRecord {
  id: string;
  task_id: string;
  requester_agent_id: string;
  reviewer_agent_id: string;
  conversation_id: string;
  branch_name: string;
  base_branch: string;
  summary: string;
  status: "pending" | "in_review" | "approved" | "changes_requested";
  feedback: string | null;
  created_at: string;
  updated_at: string;
}

export interface TaskDiffSummary {
  task_id: string;
  branch_name: string;
  base_branch: string;
  commit_count: number;
  diff_stat: string;
  uncommitted_changes: string;
  merge_command: string;
}

export interface RunProgressItem {
  kind: "init" | "thinking" | "tool" | "tool_done" | "text" | "error";
  summary: string;
  detail: string | null;
  tool_name: string | null;
  timestamp: string;
}

export interface LiveRunSnapshot {
  run_id: string;
  agent_id: string;
  agent_name: string;
  conversation_id: string;
  visibility: ConversationVisibility;
  started_at: string;
  last_event_at: string;
  step_count: number;
  current_summary: string;
  events: RunProgressItem[];
}

export type ActiveView = "messages" | "observer" | "activity";

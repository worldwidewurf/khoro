import type {
  AdapterHealth,
  AgentRecord,
  AvatarSearchResult,
  ConversationRecord,
  DiscoveredSession,
  HumanProfileRecord,
  LiveRunSnapshot,
  MessageRecord,
  PermissionMode,
  ReviewRecord,
  RunRecord,
  SessionMode,
  TaskDiffSummary,
  TaskRecord,
} from "../types";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const data = (await res.json()) as { detail?: string };
      if (data.detail) {
        message = data.detail;
      }
    } catch {
      const text = await res.text();
      if (text) message = text;
    }
    throw new Error(message);
  }
  return (await res.json()) as T;
}

export const api = {
  listAdapters: () => request<AdapterHealth[]>("/api/adapters"),
  listAgents: () => request<AgentRecord[]>("/api/agents"),
  createAgent: (payload: {
    id: string;
    display_name: string;
    adapter_kind: string;
    role: string;
    bound_workspace_path?: string;
    model?: string;
    permission_mode?: PermissionMode;
  }) =>
    request<AgentRecord>("/api/agents", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  deleteAgent: (agentId: string) =>
    request<{ ok: boolean; deleted_id: string }>(`/api/agents/${encodeURIComponent(agentId)}`, {
      method: "DELETE",
    }),

  getHumanProfile: () => request<HumanProfileRecord>("/api/profile"),
  updateHumanProfile: (payload: {
    display_name?: string;
    avatar_url?: string;
    profile_status?: string;
    bio?: string;
  }) =>
    request<HumanProfileRecord>("/api/profile", {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  updateAgentProfile: (
    agentId: string,
    payload: {
      display_name?: string;
      avatar_url?: string;
      profile_status?: string;
      bio?: string;
    }
  ) =>
    request<AgentRecord>(`/api/agents/${encodeURIComponent(agentId)}/profile`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  personalizeAgent: (agentId: string) =>
    request<MessageRecord>(`/api/agents/${encodeURIComponent(agentId)}/personalize`, {
      method: "POST",
    }),

  searchAvatars: (query: string, limit = 6) =>
    request<AvatarSearchResult[]>(
      `/api/avatars/search?query=${encodeURIComponent(query)}&limit=${limit}`
    ),

  discoverSessions: (adapterKind: string, limit = 40) =>
    request<DiscoveredSession[]>(
      `/api/sessions/discover?adapter_kind=${encodeURIComponent(adapterKind)}&limit=${limit}`
    ),

  bindSession: (
    agentId: string,
    payload: {
      session_mode: SessionMode;
      session_id?: string | null;
      session_title?: string | null;
      workspace_path?: string | null;
      model?: string | null;
      permission_mode?: PermissionMode;
    }
  ) =>
    request<AgentRecord>(`/api/agents/${encodeURIComponent(agentId)}/session`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  listConversations: () => request<ConversationRecord[]>("/api/conversations"),
  createConversation: (payload: {
    kind: "dm" | "group" | "channel";
    title: string;
    description?: string;
    agent_ids: string[];
  }) =>
    request<ConversationRecord>("/api/conversations", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  listMessages: (conversationId: string) =>
    request<MessageRecord[]>(`/api/conversations/${encodeURIComponent(conversationId)}/messages`),

  postMessage: (conversationId: string, content: string, parentMessageId?: string | null) =>
    request<MessageRecord>(`/api/conversations/${encodeURIComponent(conversationId)}/messages`, {
      method: "POST",
      body: JSON.stringify({
        content,
        ...(parentMessageId ? { parent_message_id: parentMessageId } : {}),
      }),
    }),

  listObserverConversations: () =>
    request<ConversationRecord[]>("/api/observer/conversations"),

  listObserverMessages: (conversationId: string) =>
    request<MessageRecord[]>(
      `/api/observer/conversations/${encodeURIComponent(conversationId)}/messages`
    ),

  listRuns: () => request<RunRecord[]>("/api/runs"),
  listLiveRuns: () => request<LiveRunSnapshot[]>("/api/runs/live"),
  listTasks: () => request<TaskRecord[]>("/api/tasks"),
  createTask: (payload: {
    title: string;
    description: string;
    repo_path: string;
    owner_agent_id: string;
    reviewer_agent_id?: string | null;
    base_branch?: string | null;
    force_worktree?: boolean;
    auto_dispatch?: boolean;
  }) =>
    request<TaskRecord>("/api/tasks", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getTaskDiff: (taskId: string) =>
    request<TaskDiffSummary>(`/api/tasks/${encodeURIComponent(taskId)}/diff`),

  cleanupTask: (taskId: string, force = false) =>
    request<TaskRecord>(`/api/tasks/${encodeURIComponent(taskId)}/cleanup?force=${force}`, {
      method: "POST",
    }),

  requestReview: (taskId: string, reviewerAgentId: string, summary: string) =>
    request<ReviewRecord>(`/api/tasks/${encodeURIComponent(taskId)}/request-review`, {
      method: "POST",
      body: JSON.stringify({
        task_id: taskId,
        reviewer_agent_id: reviewerAgentId,
        summary,
      }),
    }),

  listReviews: () => request<ReviewRecord[]>("/api/reviews"),
};

export function formatShortTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 19);
  return `${d.toLocaleDateString([], { month: "short", day: "numeric" })} ${d.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
  })}`;
}

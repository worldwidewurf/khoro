import React, { useState } from "react";
import { api, formatDateTime } from "../api/client";
import { Avatar } from "../components/Avatar";
import { BranchIcon, PlusIcon } from "../components/Icons";
import { LiveRunStream } from "../components/LiveRunStream";
import type {
  AdapterHealth,
  AgentRecord,
  LiveRunSnapshot,
  ReviewRecord,
  RunRecord,
  TaskDiffSummary,
  TaskRecord,
} from "../types";

interface ActivityViewProps {
  adapters: AdapterHealth[];
  agents: AgentRecord[];
  tasks: TaskRecord[];
  reviews: ReviewRecord[];
  runs: RunRecord[];
  liveRuns: LiveRunSnapshot[];
  onOpenSessionModal: (agent: AgentRecord) => void;
  onOpenAgentProfile: (agent: AgentRecord) => void;
  onOpenAddAgent: () => void;
  onOpenNewTask: () => void;
  onOpenObserverThread: (conversationId: string) => void;
  onRefreshAll: () => Promise<void>;
}

export const ActivityView: React.FC<ActivityViewProps> = ({
  adapters,
  agents,
  tasks,
  reviews,
  runs,
  liveRuns,
  onOpenSessionModal,
  onOpenAgentProfile,
  onOpenAddAgent,
  onOpenNewTask,
  onOpenObserverThread,
  onRefreshAll,
}) => {
  const [diffSummary, setDiffSummary] = useState<TaskDiffSummary | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busyTaskId, setBusyTaskId] = useState<string | null>(null);
  const [confirmRemoveAgentId, setConfirmRemoveAgentId] = useState<string | null>(null);
  const [removingAgentId, setRemovingAgentId] = useState<string | null>(null);

  const runningCount = agents.filter((a) => a.status === "running").length;
  const detectedHarnesses = adapters.filter((a) => a.available).length;
  const activeTasks = tasks.filter((t) => t.status !== "closed").length;
  const openReviews = reviews.filter(
    (r) => r.status === "pending" || r.status === "in_review"
  ).length;
  const failedRuns = runs.filter((r) => r.status === "failed").length;

  const adapterMap = new Map(adapters.map((a) => [a.adapter_kind, a]));

  const handleInspectDiff = async (taskId: string) => {
    setActionError(null);
    setBusyTaskId(taskId);
    try {
      const summary = await api.getTaskDiff(taskId);
      setDiffSummary(summary);
    } catch (err: unknown) {
      setActionError(err instanceof Error ? err.message : "Could not inspect branch diff.");
    } finally {
      setBusyTaskId(null);
    }
  };

  const handleTriggerReview = async (task: TaskRecord) => {
    const peer =
      task.reviewer_agent_id ??
      agents.find((a) => a.id !== task.owner_agent_id)?.id;
    if (!peer) {
      setActionError("No peer agent available to review this task.");
      return;
    }
    setActionError(null);
    setBusyTaskId(task.id);
    try {
      const review = await api.requestReview(
        task.id,
        peer,
        `Independent peer review requested for ${task.branch_name} (${task.title}).`
      );
      await onRefreshAll();
      onOpenObserverThread(review.conversation_id);
    } catch (err: unknown) {
      setActionError(err instanceof Error ? err.message : "Failed to start peer review.");
    } finally {
      setBusyTaskId(null);
    }
  };

  const handleCleanup = async (task: TaskRecord) => {
    setActionError(null);
    setBusyTaskId(task.id);
    try {
      await api.cleanupTask(task.id, false);
      await onRefreshAll();
    } catch (err: unknown) {
      setActionError(err instanceof Error ? err.message : "Worktree cleanup failed.");
    } finally {
      setBusyTaskId(null);
    }
  };

  const handleRemoveAgent = async (agent: AgentRecord) => {
    if (confirmRemoveAgentId !== agent.id) {
      setConfirmRemoveAgentId(agent.id);
      return;
    }
    setActionError(null);
    setRemovingAgentId(agent.id);
    try {
      await api.deleteAgent(agent.id);
      setConfirmRemoveAgentId(null);
      await onRefreshAll();
    } catch (err: unknown) {
      setActionError(err instanceof Error ? err.message : "Could not remove agent.");
    } finally {
      setRemovingAgentId(null);
    }
  };

  return (
    <main className="activity-view">
      {actionError && <div className="error-line">{actionError}</div>}

      <section className="summary-strip" aria-label="Operational metrics">
        <div className="summary-cell">
          <span className="mono-label">Agents active</span>
          <span className="summary-value">
            {runningCount}/{agents.length}
          </span>
        </div>
        <div className="summary-cell">
          <span className="mono-label">Active tasks</span>
          <span className="summary-value">{activeTasks}</span>
        </div>
        <div className="summary-cell">
          <span className="mono-label">Open reviews</span>
          <span className="summary-value">{openReviews}</span>
        </div>
        <div className="summary-cell">
          <span className="mono-label">Failed runs</span>
          <span className={`summary-value ${failedRuns > 0 ? "is-alert" : ""}`}>
            {failedRuns}
          </span>
        </div>
      </section>

      <section className="panel">
        <div className="panel-head">
          <div>
            <h2 className="panel-title">Agents &amp; Native Session Bindings</h2>
            <div className="mono-label">
              {detectedHarnesses} of {adapters.length} CLI harnesses detected · strict resume
              continuity · plug in any installed coding CLI
            </div>
          </div>
          <button type="button" className="btn btn-primary btn-sm" onClick={onOpenAddAgent}>
            <PlusIcon />
            <span>Add Agent</span>
          </button>
        </div>
        <div className="table-wrap">
          {agents.length === 0 ? (
            <div className="empty-state">
              <p>
                No agents configured yet. Click <strong>Add Agent</strong> to choose from{" "}
                {adapters.length} supported CLI harnesses (Claude Code, Antigravity, Codex, Gemini
                CLI, OpenCode, Hermes, Muse, Kiro, Droid, and more).
              </p>
            </div>
          ) : (
            <table className="data-table">
            <thead>
              <tr>
                <th>#</th>
                <th>Agent</th>
                <th>Status</th>
                <th>Harness</th>
                <th>Session Continuity</th>
                <th>Workspace</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {agents.map((agent, idx) => {
                const health = adapterMap.get(agent.adapter_kind);
                return (
                  <tr key={agent.id}>
                    <td className="mono-cell">{String(idx + 1).padStart(2, "0")}</td>
                    <td>
                      <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                        <Avatar
                          name={agent.display_name}
                          avatarUrl={agent.avatar_url}
                          status={agent.status}
                          size={32}
                        />
                        <div>
                          <strong>{agent.display_name}</strong>
                          <div className="muted-cell">
                            {agent.profile_status || `${agent.id} · ${agent.role}`}
                          </div>
                          {agent.last_error && (
                            <div className="warning-line" style={{ marginTop: 4 }}>
                              {agent.last_error}
                            </div>
                          )}
                        </div>
                      </div>
                    </td>
                    <td>
                      <span
                        className={`badge ${
                          agent.status === "running"
                            ? "badge-running"
                            : agent.status === "error"
                            ? "badge-error"
                            : "badge-ok"
                        }`}
                      >
                        <span className="status-sq" />
                        {agent.status}
                      </span>
                    </td>
                    <td>
                      <div className="mono-cell">{agent.adapter_kind}</div>
                      <div className="muted-cell">
                        {health?.available ? health.version ?? "Available" : health?.detail ?? "Checking"}
                      </div>
                    </td>
                    <td>
                      <div className="mono-cell">
                        {agent.session_mode === "resume" && agent.bound_session_id
                          ? `RESUME ${agent.bound_session_id.slice(0, 12)}`
                          : agent.session_mode === "new"
                          ? "NEW ON NEXT TURN"
                          : "UNBOUND"}
                      </div>
                      {agent.bound_session_title && (
                        <div className="muted-cell">{agent.bound_session_title}</div>
                      )}
                    </td>
                    <td className="mono-cell">{agent.bound_workspace_path ?? "—"}</td>
                    <td>
                      <div className="row-actions">
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => onOpenAgentProfile(agent)}
                        >
                          Profile
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => onOpenSessionModal(agent)}
                        >
                          Bind Session
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm btn-danger"
                          disabled={agent.status === "running" || removingAgentId === agent.id}
                          onClick={() => void handleRemoveAgent(agent)}
                          onBlur={() => {
                            if (confirmRemoveAgentId === agent.id) setConfirmRemoveAgentId(null);
                          }}
                        >
                          {removingAgentId === agent.id
                            ? "Removing…"
                            : confirmRemoveAgentId === agent.id
                            ? "Confirm remove"
                            : "Remove"}
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          )}
        </div>
      </section>

      <section className="panel">
        <div className="panel-head">
          <div>
            <h2 className="panel-title">Engineering Tasks, Git Isolation &amp; Reviews</h2>
            <div className="mono-label">
              Protected branches blocked · single-writer checkout leases · human controls final
              merge
            </div>
          </div>
          <button type="button" className="btn btn-primary btn-sm" onClick={onOpenNewTask}>
            <PlusIcon />
            <span>New Task</span>
          </button>
        </div>
        <div className="table-wrap">
          {tasks.length === 0 ? (
            <div className="empty-state">
              <p>
                No engineering tasks created yet. Assign a task to create an isolated{" "}
                <code className="inline-code">ws-team/&lt;agent&gt;/&lt;task&gt;</code> branch and
                temporary worktree when needed.
              </p>
            </div>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Task</th>
                  <th>Owner / Reviewer</th>
                  <th>Branch &amp; Checkout</th>
                  <th>Status</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {tasks.map((task, idx) => (
                  <tr key={task.id}>
                    <td className="mono-cell">{String(idx + 1).padStart(2, "0")}</td>
                    <td>
                      <strong>{task.title}</strong>
                      <div className="muted-cell">{task.repo_path}</div>
                    </td>
                    <td className="mono-cell">
                      <div>owner: {task.owner_agent_id}</div>
                      <div className="muted-cell">
                        reviewer: {task.reviewer_agent_id ?? "none"}
                      </div>
                    </td>
                    <td>
                      <div className="mono-cell" style={{ display: "flex", alignItems: "center", gap: 6 }}>
                        <BranchIcon size={12} />
                        <span>{task.branch_name}</span>
                      </div>
                      <div className="muted-cell">
                        {task.is_worktree ? "Worktree: " : "Checkout: "}
                        {task.checkout_path}
                      </div>
                      <div className="muted-cell">
                        Lease: {task.lease_active ? "ACTIVE WRITE LOCK" : "RELEASED"}
                      </div>
                    </td>
                    <td>
                      <span
                        className={`badge ${
                          task.status === "ready_for_human_merge" || task.status === "approved"
                            ? "badge-ok"
                            : task.status === "changes_requested"
                            ? "badge-warn"
                            : task.status === "closed"
                            ? ""
                            : "badge-running"
                        }`}
                      >
                        {task.status.replaceAll("_", " ")}
                      </span>
                    </td>
                    <td>
                      <div className="row-actions">
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={busyTaskId === task.id}
                          onClick={() => handleInspectDiff(task.id)}
                        >
                          Diff / Merge
                        </button>
                        {task.status !== "closed" && (
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={busyTaskId === task.id}
                            onClick={() => handleTriggerReview(task)}
                          >
                            Request Review
                          </button>
                        )}
                        {task.review_conversation_id && (
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => onOpenObserverThread(task.review_conversation_id!)}
                          >
                            Observe Review
                          </button>
                        )}
                        {task.lease_active && (
                          <button
                            type="button"
                            className="btn btn-sm btn-danger"
                            disabled={busyTaskId === task.id}
                            onClick={() => handleCleanup(task)}
                          >
                            Release{task.is_worktree ? " & Remove Worktree" : ""}
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </section>

      <section className="panel">
        <div className="panel-head">
          <div>
            <h2 className="panel-title">Recent Execution Runs &amp; Errors</h2>
            <div className="mono-label">Native CLI invocations, session IDs, duration, and errors</div>
          </div>
        </div>
        <LiveRunStream runs={liveRuns} />
        <div className="table-wrap">
          {runs.length === 0 ? (
            <div className="empty-state">
              <p>No agent turns recorded yet. Send a message in Messages to trigger a native run.</p>
            </div>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Agent</th>
                  <th>Status</th>
                  <th>Mode / Session</th>
                  <th>Duration</th>
                  <th>Summary / Error</th>
                </tr>
              </thead>
              <tbody>
                {runs.slice(0, 30).map((run) => {
                  const activeSnap = liveRuns.find((l) => l.run_id === run.id);
                  return (
                    <tr key={run.id}>
                      <td className="mono-cell">{formatDateTime(run.created_at)}</td>
                      <td className="mono-cell">{run.agent_id}</td>
                      <td>
                        <span
                          className={`badge ${
                            run.status === "completed"
                              ? "badge-ok"
                              : run.status === "failed"
                              ? "badge-error"
                              : "badge-running"
                          }`}
                        >
                          {run.status}
                        </span>
                      </td>
                      <td className="mono-cell">
                        {run.session_mode.toUpperCase()}{" "}
                        {(run.actual_session_id || run.requested_session_id || "—").slice(0, 10)}
                      </td>
                      <td className="mono-cell">
                        {run.duration_ms != null
                          ? `${(run.duration_ms / 1000).toFixed(1)}s`
                          : activeSnap
                          ? `${activeSnap.step_count} steps`
                          : "—"}
                      </td>
                      <td>
                        {run.error_message ? (
                          <div className="warning-line">{run.error_message}</div>
                        ) : activeSnap ? (
                          <div className="mono-cell">{activeSnap.current_summary}</div>
                        ) : (
                          <div className="muted-cell">
                            {run.response_preview || run.prompt_preview}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </section>

      {diffSummary && (
        <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="diff-modal-title">
          <div className="modal-box">
            <div className="modal-head">
              <div>
                <h2 id="diff-modal-title" className="panel-title">
                  Human Integration · {diffSummary.branch_name}
                </h2>
                <div className="mono-label">
                  {diffSummary.commit_count} commit(s) ahead of {diffSummary.base_branch}
                </div>
              </div>
              <button type="button" className="btn btn-sm" onClick={() => setDiffSummary(null)}>
                Close
              </button>
            </div>
            <div className="modal-body">
              <div className="field-group">
                <span className="mono-label">Diff summary</span>
                <pre className="code-block">{diffSummary.diff_stat}</pre>
              </div>
              {diffSummary.uncommitted_changes && (
                <div className="field-group">
                  <span className="mono-label">Uncommitted files in checkout</span>
                  <pre className="code-block">{diffSummary.uncommitted_changes}</pre>
                </div>
              )}
              <div className="field-group">
                <span className="mono-label">Manual merge command (Khoro never auto-merges)</span>
                <pre className="code-block">{diffSummary.merge_command}</pre>
              </div>
            </div>
            <div className="modal-foot">
              <button type="button" className="btn btn-primary" onClick={() => setDiffSummary(null)}>
                Done
              </button>
            </div>
          </div>
        </div>
      )}
    </main>
  );
};

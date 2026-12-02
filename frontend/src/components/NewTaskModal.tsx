import React, { useState } from "react";
import { api } from "../api/client";
import type { AgentRecord, TaskRecord } from "../types";

interface NewTaskModalProps {
  agents: AgentRecord[];
  defaultRepoPath: string;
  onClose: () => void;
  onCreated: (task: TaskRecord) => void;
}

export const NewTaskModal: React.FC<NewTaskModalProps> = ({
  agents,
  defaultRepoPath,
  onClose,
  onCreated,
}) => {
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [repoPath, setRepoPath] = useState(defaultRepoPath);
  const [ownerId, setOwnerId] = useState(agents[0]?.id ?? "claude");
  const [reviewerId, setReviewerId] = useState(agents[1]?.id ?? "");
  const [baseBranch, setBaseBranch] = useState("");
  const [forceWorktree, setForceWorktree] = useState(false);
  const [autoDispatch, setAutoDispatch] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!title.trim() || !repoPath.trim()) {
      setError("Title and repository path are required.");
      return;
    }
    setSaving(true);
    try {
      const task = await api.createTask({
        title: title.trim(),
        description: description.trim(),
        repo_path: repoPath.trim(),
        owner_agent_id: ownerId,
        reviewer_agent_id: reviewerId && reviewerId !== ownerId ? reviewerId : null,
        base_branch: baseBranch.trim() || null,
        force_worktree: forceWorktree,
        auto_dispatch: autoDispatch,
      });
      onCreated(task);
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to create task.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="task-modal-title">
      <form className="modal-box" onSubmit={handleSubmit}>
        <div className="modal-head">
          <div>
            <h2 id="task-modal-title" className="panel-title">
              New Engineering Assignment
            </h2>
            <div className="mono-label">
              Creates identifiable ws-team/&lt;agent&gt;/&lt;task&gt; branch · preserves uncommitted work
            </div>
          </div>
          <button type="button" className="btn btn-sm" onClick={onClose}>
            Close
          </button>
        </div>

        <div className="modal-body">
          {error && <div className="error-line">{error}</div>}

          <div className="field-group">
            <label htmlFor="task-title-input" className="mono-label">
              Task title
            </label>
            <input
              id="task-title-input"
              type="text"
              className="field-input"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g. Add webhook signature check"
              autoFocus
            />
          </div>

          <div className="field-grid">
            <div className="field-group">
              <label htmlFor="task-repo-input" className="mono-label">
                Git repository path
              </label>
              <input
                id="task-repo-input"
                type="text"
                className="field-input mono-cell"
                value={repoPath}
                onChange={(e) => setRepoPath(e.target.value)}
              />
            </div>

            <div className="field-group">
              <label htmlFor="task-base-input" className="mono-label">
                Base branch (optional)
              </label>
              <input
                id="task-base-input"
                type="text"
                className="field-input mono-cell"
                value={baseBranch}
                onChange={(e) => setBaseBranch(e.target.value)}
                placeholder="Auto-detect default branch"
              />
            </div>
          </div>

          <div className="field-grid">
            <div className="field-group">
              <label htmlFor="task-owner-select" className="mono-label">
                Implementing agent (exclusive writer lease)
              </label>
              <select
                id="task-owner-select"
                className="field-select"
                value={ownerId}
                onChange={(e) => setOwnerId(e.target.value)}
              >
                {agents.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.display_name} ({a.id})
                  </option>
                ))}
              </select>
            </div>

            <div className="field-group">
              <label htmlFor="task-reviewer-select" className="mono-label">
                Peer reviewer (read-only)
              </label>
              <select
                id="task-reviewer-select"
                className="field-select"
                value={reviewerId}
                onChange={(e) => setReviewerId(e.target.value)}
              >
                <option value="">None yet</option>
                {agents
                  .filter((a) => a.id !== ownerId)
                  .map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.display_name} ({a.id})
                    </option>
                  ))}
              </select>
            </div>
          </div>

          <div className="field-group">
            <label htmlFor="task-desc-input" className="mono-label">
              Scope &amp; acceptance notes
            </label>
            <textarea
              id="task-desc-input"
              className="field-textarea"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Describe what to implement and tests to run."
            />
          </div>

          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={forceWorktree}
              onChange={(e) => setForceWorktree(e.target.checked)}
            />
            <span>
              Force isolated Git worktree (automatic whenever dirty files or concurrent tasks exist)
            </span>
          </label>

          <label className="checkbox-row">
            <input
              type="checkbox"
              checked={autoDispatch}
              onChange={(e) => setAutoDispatch(e.target.checked)}
            />
            <span>Dispatch kickoff prompt to implementing agent immediately</span>
          </label>
        </div>

        <div className="modal-foot">
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={saving}>
            {saving ? "Preparing…" : "Create Task"}
          </button>
        </div>
      </form>
    </div>
  );
};

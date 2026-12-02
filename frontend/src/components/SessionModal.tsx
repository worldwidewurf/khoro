import React, { useEffect, useState } from "react";
import { api, formatDateTime } from "../api/client";
import type { AgentRecord, DiscoveredSession, PermissionMode, SessionMode } from "../types";

interface SessionModalProps {
  agent: AgentRecord;
  onClose: () => void;
  onUpdated: (agent: AgentRecord) => void;
}

export const SessionModal: React.FC<SessionModalProps> = ({ agent, onClose, onUpdated }) => {
  const [sessions, setSessions] = useState<DiscoveredSession[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const [sessionMode, setSessionMode] = useState<SessionMode>(agent.session_mode);
  const [selectedId, setSelectedId] = useState<string>(agent.bound_session_id ?? "");
  const [selectedTitle, setSelectedTitle] = useState<string>(agent.bound_session_title ?? "");
  const [workspacePath, setWorkspacePath] = useState<string>(agent.bound_workspace_path ?? "");
  const [workspaceEdited, setWorkspaceEdited] = useState(false);
  const [model, setModel] = useState<string>(agent.model ?? "");
  const [permissionMode, setPermissionMode] = useState<PermissionMode>(agent.permission_mode);
  const [filterText, setFilterText] = useState("");

  useEffect(() => {
    let active = true;
    setLoading(true);
    api
      .discoverSessions(agent.adapter_kind, 50)
      .then((list) => {
        if (active) setSessions(list);
      })
      .catch((err: unknown) => {
        if (active) setError(err instanceof Error ? err.message : "Discovery failed.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [agent.adapter_kind]);

  const filtered = sessions.filter((s) => {
    const q = filterText.trim().toLowerCase();
    if (!q) return true;
    return (
      s.title.toLowerCase().includes(q) ||
      s.session_id.toLowerCase().includes(q) ||
      (s.workspace_path ?? "").toLowerCase().includes(q)
    );
  });

  const matchedSession = sessions.find((s) => s.session_id === selectedId.trim()) ?? null;
  const workspaceMismatch =
    sessionMode === "resume" &&
    matchedSession?.workspace_path &&
    workspacePath.trim() &&
    matchedSession.workspace_path !== workspacePath.trim();

  const handlePickSession = (item: DiscoveredSession) => {
    setSessionMode("resume");
    setSelectedId(item.session_id);
    setSelectedTitle(item.title);
    setWorkspacePath(item.workspace_path ?? "");
    setWorkspaceEdited(false);
  };

  const handleSessionIdChange = (nextId: string) => {
    setSelectedId(nextId);
    const trimmed = nextId.trim();
    const match = sessions.find((s) => s.session_id === trimmed);
    if (match) {
      setSelectedTitle(match.title);
      if (!workspaceEdited) {
        setWorkspacePath(match.workspace_path ?? "");
      }
    } else if (trimmed !== (agent.bound_session_id ?? "")) {
      setSelectedTitle("");
      if (!workspaceEdited) {
        setWorkspacePath("");
      }
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    const trimmedId = selectedId.trim();
    if (sessionMode === "resume" && !trimmedId) {
      setError("Select or enter a native session ID to resume.");
      return;
    }
    const switchingUnedited =
      sessionMode === "resume" &&
      trimmedId !== (agent.bound_session_id ?? "") &&
      !workspaceEdited &&
      workspacePath.trim() === (agent.bound_workspace_path ?? "");

    setSaving(true);
    try {
      const updated = await api.bindSession(agent.id, {
        session_mode: sessionMode,
        session_id: sessionMode === "resume" ? trimmedId : null,
        session_title: sessionMode === "resume" ? selectedTitle || null : null,
        workspace_path: switchingUnedited ? null : workspacePath.trim() || null,
        model: model.trim(),
        permission_mode: permissionMode,
      });
      onUpdated(updated);
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to save session binding.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="session-modal-title">
      <form className="modal-box" onSubmit={handleSubmit}>
        <div className="modal-head">
          <div>
            <h2 id="session-modal-title" className="panel-title">
              Native Session · {agent.display_name}
            </h2>
            <div className="mono-label">Adapter: {agent.adapter_kind}</div>
          </div>
          <button type="button" className="btn btn-sm" onClick={onClose}>
            Close
          </button>
        </div>

        <div className="modal-body">
          {error && <div className="error-line">{error}</div>}

          <div className="field-grid">
            <div className="field-group">
              <label htmlFor="session-mode-select" className="mono-label">
                Continuity mode
              </label>
              <select
                id="session-mode-select"
                className="field-select"
                value={sessionMode}
                onChange={(e) => setSessionMode(e.target.value as SessionMode)}
              >
                <option value="resume">Resume existing native session (strict)</option>
                <option value="new">Start fresh native session on next turn</option>
                <option value="unbound">Unbound (block runs until session chosen)</option>
              </select>
            </div>

            <div className="field-group">
              <label htmlFor="perm-mode-select" className="mono-label">
                Permission mode
              </label>
              <select
                id="perm-mode-select"
                className="field-select"
                value={permissionMode}
                onChange={(e) => setPermissionMode(e.target.value as PermissionMode)}
              >
                <option value="auto">
                  {agent.adapter_kind === "claude_code"
                    ? "Auto (recommended — edits + safe git/test commands)"
                    : "Auto (edits + local dev commands)"}
                </option>
                <option value="accept_edits">
                  {agent.adapter_kind === "antigravity"
                    ? "Accept edits (recommended — edits + local dev commands)"
                    : "Accept edits only (blocks shell/git in headless mode)"}
                </option>
                <option value="plan">Plan (read-only + git/test inspection)</option>
                <option value="unrestricted">
                  Unrestricted local (skip all prompts — use with care)
                </option>
                <option value="default">Native CLI default</option>
              </select>
              {permissionMode === "unrestricted" && (
                <div className="warning-line">
                  Skips all CLI permission prompts in headless turns (only use for trusted local
                  repos).
                </div>
              )}
            </div>
          </div>

          <div className="field-grid">
            <div className="field-group">
              <label htmlFor="workspace-input" className="mono-label">
                Workspace directory
              </label>
              <input
                id="workspace-input"
                type="text"
                className="field-input"
                value={workspacePath}
                onChange={(e) => {
                  setWorkspacePath(e.target.value);
                  setWorkspaceEdited(true);
                }}
                placeholder="Blank = auto-match bound session workspace"
              />
              {workspaceMismatch && matchedSession?.workspace_path && (
                <div className="warning-line">
                  Differs from this session&apos;s native directory ({matchedSession.workspace_path}).
                </div>
              )}
            </div>

            <div className="field-group">
              <label htmlFor="model-input" className="mono-label">
                Model override (optional)
              </label>
              <input
                id="model-input"
                type="text"
                className="field-input"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                placeholder="Blank = native harness default"
              />
            </div>
          </div>

          {sessionMode === "resume" && (
            <div className="field-group">
              <label htmlFor="session-id-input" className="mono-label">
                Bound native session ID (fails loudly if missing; never substitutes a new session)
              </label>
              <input
                id="session-id-input"
                type="text"
                className="field-input mono-cell"
                value={selectedId}
                onChange={(e) => handleSessionIdChange(e.target.value)}
                placeholder="Pick a discovered session below or paste a native session UUID"
              />
            </div>
          )}

          <div className="field-group">
            <label htmlFor="session-filter-input" className="mono-label">
              Discovered native sessions ({sessions.length})
            </label>
            <input
              id="session-filter-input"
              type="text"
              className="field-input"
              value={filterText}
              onChange={(e) => setFilterText(e.target.value)}
              placeholder="Filter by title, workspace path, or session ID"
            />
            {loading ? (
              <div className="muted-cell">Scanning native session store read-only…</div>
            ) : filtered.length === 0 ? (
              <div className="muted-cell">No discovered sessions match this filter.</div>
            ) : (
              <div className="session-list">
                {filtered.map((item) => (
                  <button
                    key={item.session_id}
                    type="button"
                    className={`session-option ${
                      sessionMode === "resume" && selectedId === item.session_id ? "is-selected" : ""
                    }`}
                    onClick={() => handlePickSession(item)}
                  >
                    <div className="rail-item-top">
                      <span className="rail-item-title">{item.title}</span>
                      <span className="mono-label">{formatDateTime(item.modified_at)}</span>
                    </div>
                    <div className="rail-item-meta">
                      <span>{item.workspace_path ?? "Workspace unknown"}</span>
                      <span>
                        {item.session_id.slice(0, 8)}
                        {item.step_count != null ? ` · ${item.step_count} steps` : ""}
                        {item.git_branch ? ` · ${item.git_branch}` : ""}
                      </span>
                    </div>
                    {item.protected_warning && (
                      <div className="warning-line">{item.protected_warning}</div>
                    )}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="modal-foot">
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={saving}>
            {saving ? "Saving…" : "Save Binding"}
          </button>
        </div>
      </form>
    </div>
  );
};

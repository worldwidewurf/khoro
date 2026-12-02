import React, { useMemo, useState } from "react";
import { api } from "../api/client";
import type { AdapterHealth, AgentRecord, PermissionMode } from "../types";

interface AddAgentModalProps {
  adapters: AdapterHealth[];
  existingAgents: AgentRecord[];
  defaultWorkspace: string;
  onClose: () => void;
  onCreated: (agent: AgentRecord) => void;
}

function nextUniqueAgentId(baseId: string, existingIds: Set<string>): string {
  const cleaned = baseId.toLowerCase().replace(/[^a-z0-9_-]/g, "") || "agent";
  if (!existingIds.has(cleaned)) return cleaned;
  let n = 2;
  while (existingIds.has(`${cleaned}-${n}`)) {
    n += 1;
  }
  return `${cleaned}-${n}`;
}

export const AddAgentModal: React.FC<AddAgentModalProps> = ({
  adapters,
  existingAgents,
  defaultWorkspace,
  onClose,
  onCreated,
}) => {
  const existingIds = useMemo(() => new Set(existingAgents.map((a) => a.id)), [existingAgents]);
  const initialAdapter = useMemo(() => {
    const unusedInstalled = adapters.find(
      (a) => a.available && !existingAgents.some((ag) => ag.adapter_kind === a.adapter_kind)
    );
    return unusedInstalled ?? adapters.find((a) => a.available) ?? adapters[0] ?? null;
  }, [adapters, existingAgents]);

  const [selectedKind, setSelectedKind] = useState<string>(initialAdapter?.adapter_kind ?? "");
  const [filterText, setFilterText] = useState("");
  const [agentId, setAgentId] = useState<string>(() =>
    initialAdapter
      ? nextUniqueAgentId(initialAdapter.default_agent_id || initialAdapter.adapter_kind, existingIds)
      : ""
  );
  const [displayName, setDisplayName] = useState<string>(
    initialAdapter?.display_name || initialAdapter?.adapter_kind || ""
  );
  const [role, setRole] = useState("Software Engineer");
  const [workspacePath, setWorkspacePath] = useState(defaultWorkspace);
  const [model, setModel] = useState("");
  const [permissionMode, setPermissionMode] = useState<PermissionMode>(
    initialAdapter?.default_permission_mode ?? "accept_edits"
  );
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selectedAdapter = adapters.find((a) => a.adapter_kind === selectedKind) ?? null;
  const availableCount = adapters.filter((a) => a.available).length;

  const filteredAdapters = adapters.filter((a) => {
    const q = filterText.trim().toLowerCase();
    if (!q) return true;
    return (
      a.display_name.toLowerCase().includes(q) ||
      a.adapter_kind.toLowerCase().includes(q) ||
      a.binary_name.toLowerCase().includes(q)
    );
  });

  const handleSelectAdapter = (item: AdapterHealth) => {
    setSelectedKind(item.adapter_kind);
    const nextId = nextUniqueAgentId(item.default_agent_id || item.adapter_kind, existingIds);
    setAgentId(nextId);
    const suffix = nextId.match(/-(\d+)$/)?.[1];
    setDisplayName(
      suffix ? `${item.display_name || item.adapter_kind} ${suffix}` : item.display_name || item.adapter_kind
    );
    setPermissionMode(item.default_permission_mode || "accept_edits");
    setError(null);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    const trimmedId = agentId.trim().toLowerCase();
    if (!selectedKind) {
      setError("Pick a coding CLI harness first.");
      return;
    }
    if (!/^[a-z0-9][a-z0-9_-]{1,31}$/.test(trimmedId)) {
      setError("Agent ID must be 2–32 lowercase letters, numbers, hyphens, or underscores.");
      return;
    }
    if (!displayName.trim()) {
      setError("Display name is required.");
      return;
    }

    setSaving(true);
    try {
      const created = await api.createAgent({
        id: trimmedId,
        display_name: displayName.trim(),
        adapter_kind: selectedKind,
        role: role.trim() || "Software Engineer",
        bound_workspace_path: workspacePath.trim() || undefined,
        model: model.trim() || undefined,
        permission_mode: permissionMode,
      });
      onCreated(created);
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Could not add agent.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="add-agent-title">
      <form className="modal-box" onSubmit={handleSubmit}>
        <div className="modal-head">
          <div>
            <h2 id="add-agent-title" className="panel-title">
              Add Coding Agent
            </h2>
            <div className="mono-label">
              {availableCount} of {adapters.length} supported CLI harnesses detected on this machine
            </div>
          </div>
          <button type="button" className="btn btn-sm" onClick={onClose}>
            Close
          </button>
        </div>

        <div className="modal-body">
          {error && <div className="error-line">{error}</div>}

          <div className="field-group">
            <label htmlFor="harness-filter" className="mono-label">
              Choose a CLI harness (installed harnesses appear first)
            </label>
            <input
              id="harness-filter"
              type="text"
              className="field-input"
              value={filterText}
              onChange={(e) => setFilterText(e.target.value)}
              placeholder="Filter: claude, codex, gemini, opencode, hermes, muse, kiro, droid, aider…"
            />
            <div className="harness-grid">
              {filteredAdapters.map((item) => {
                const isSelected = item.adapter_kind === selectedKind;
                return (
                  <button
                    key={item.adapter_kind}
                    type="button"
                    className={`harness-card ${isSelected ? "is-selected" : ""} ${
                      !item.available ? "is-missing" : ""
                    }`}
                    onClick={() => handleSelectAdapter(item)}
                  >
                    <div className="harness-card-top">
                      <span className="harness-card-name">
                        <span
                          className={`status-sq ${
                            item.available ? "harness-sq-ok" : "harness-sq-missing"
                          }`}
                        />
                        <strong>{item.display_name || item.adapter_kind}</strong>
                      </span>
                      <span className="mono-label">{item.binary_name || item.adapter_kind}</span>
                    </div>
                    <div className="harness-card-meta">
                      {item.available ? (
                        <span>{item.version || "Detected on PATH"}</span>
                      ) : (
                        <span>Not installed · {item.install_hint || "install CLI"}</span>
                      )}
                    </div>
                    <div className="harness-tags">
                      <span className="mono-label">{item.category}</span>
                      {item.supports_resume && <span className="mono-label">resume</span>}
                      {item.supports_mcp && <span className="mono-label">mcp</span>}
                    </div>
                  </button>
                );
              })}
            </div>
          </div>

          {selectedAdapter && !selectedAdapter.available && (
            <div className="warning-line">
              `{selectedAdapter.binary_name}` is not currently on PATH. You can still add this agent
              now and install it via: {selectedAdapter.install_hint || "its CLI installer"}.
            </div>
          )}

          <div className="field-grid">
            <div className="field-group">
              <label htmlFor="new-agent-id" className="mono-label">
                Agent handle (@mention ID)
              </label>
              <input
                id="new-agent-id"
                type="text"
                className="field-input mono-cell"
                value={agentId}
                onChange={(e) => setAgentId(e.target.value)}
                placeholder="codex"
              />
            </div>

            <div className="field-group">
              <label htmlFor="new-agent-name" className="mono-label">
                Display name
              </label>
              <input
                id="new-agent-name"
                type="text"
                className="field-input"
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
                placeholder="OpenAI Codex CLI"
              />
            </div>
          </div>

          <div className="field-grid">
            <div className="field-group">
              <label htmlFor="new-agent-role" className="mono-label">
                Role
              </label>
              <input
                id="new-agent-role"
                type="text"
                className="field-input"
                value={role}
                onChange={(e) => setRole(e.target.value)}
              />
            </div>

            <div className="field-group">
              <label htmlFor="new-agent-perm" className="mono-label">
                Permission mode
              </label>
              <select
                id="new-agent-perm"
                className="field-select"
                value={permissionMode}
                onChange={(e) => setPermissionMode(e.target.value as PermissionMode)}
              >
                <option value="auto">Auto (edits + safe dev commands)</option>
                <option value="accept_edits">Accept edits</option>
                <option value="plan">Plan (read-only)</option>
                <option value="unrestricted">Unrestricted local (skip prompts)</option>
                <option value="default">Native CLI default</option>
              </select>
            </div>
          </div>

          <div className="field-grid">
            <div className="field-group">
              <label htmlFor="new-agent-workspace" className="mono-label">
                Default workspace directory
              </label>
              <input
                id="new-agent-workspace"
                type="text"
                className="field-input"
                value={workspacePath}
                onChange={(e) => setWorkspacePath(e.target.value)}
                placeholder="/path/to/your/repo"
              />
            </div>

            <div className="field-group">
              <label htmlFor="new-agent-model" className="mono-label">
                Model override (optional)
              </label>
              <input
                id="new-agent-model"
                type="text"
                className="field-input"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                placeholder="Blank = native CLI default"
              />
            </div>
          </div>
        </div>

        <div className="modal-foot">
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={saving || !selectedKind}>
            {saving ? "Adding…" : "Add Agent"}
          </button>
        </div>
      </form>
    </div>
  );
};

import React, { useState } from "react";
import { api } from "../api/client";
import type { AgentRecord, ConversationRecord } from "../types";

interface NewGroupModalProps {
  agents: AgentRecord[];
  onClose: () => void;
  onCreated: (conv: ConversationRecord) => void;
}

export const NewGroupModal: React.FC<NewGroupModalProps> = ({ agents, onClose, onCreated }) => {
  const [kind, setKind] = useState<"channel" | "group">("channel");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [selected, setSelected] = useState<string[]>(agents.map((a) => a.id));
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const toggleAgent = (id: string) => {
    setSelected((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]
    );
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!title.trim()) {
      setError("Enter a channel or group name.");
      return;
    }
    if (selected.length === 0) {
      setError("Select at least one agent.");
      return;
    }
    setSaving(true);
    try {
      const conv = await api.createConversation({
        kind,
        title: title.trim(),
        description: description.trim(),
        agent_ids: selected,
      });
      onCreated(conv);
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Could not create channel.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="group-modal-title"
    >
      <form className="modal-box" onSubmit={handleSubmit}>
        <div className="modal-head">
          <h2 id="group-modal-title" className="panel-title">
            New Channel or Group
          </h2>
          <button type="button" className="btn btn-sm" onClick={onClose}>
            Close
          </button>
        </div>

        <div className="modal-body">
          {error && <div className="error-line">{error}</div>}

          <div className="field-grid">
            <div className="field-group">
              <label htmlFor="channel-kind-select" className="mono-label">
                Type
              </label>
              <select
                id="channel-kind-select"
                className="field-select"
                value={kind}
                onChange={(e) => setKind(e.target.value as "channel" | "group")}
              >
                <option value="channel">Channel (#topic — agents can post freely)</option>
                <option value="group">Group conversation</option>
              </select>
            </div>

            <div className="field-group">
              <label htmlFor="group-title-input" className="mono-label">
                {kind === "channel" ? "Channel name" : "Group title"}
              </label>
              <input
                id="group-title-input"
                type="text"
                className="field-input"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder={kind === "channel" ? "e.g. random, music, ideas" : "e.g. Auth refactor"}
                autoFocus
              />
            </div>
          </div>

          <div className="field-group">
            <label htmlFor="channel-desc-input" className="mono-label">
              Topic / description (optional)
            </label>
            <input
              id="channel-desc-input"
              type="text"
              className="field-input"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="What can humans and agents post here?"
            />
          </div>

          <div className="field-group">
            <span className="mono-label">Members</span>
            {agents.map((agent) => (
              <label key={agent.id} className="checkbox-row">
                <input
                  type="checkbox"
                  checked={selected.includes(agent.id)}
                  onChange={() => toggleAgent(agent.id)}
                />
                <span>
                  <strong>{agent.display_name}</strong>{" "}
                  <span className="muted-cell">({agent.role})</span>
                </span>
              </label>
            ))}
          </div>
        </div>

        <div className="modal-foot">
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={saving}>
            {saving ? "Creating…" : kind === "channel" ? "Create channel" : "Create group"}
          </button>
        </div>
      </form>
    </div>
  );
};

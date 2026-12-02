import React, { useState } from "react";
import { api } from "../api/client";
import type { AgentRecord, AvatarSearchResult, HumanProfileRecord } from "../types";
import { Avatar } from "./Avatar";

interface ProfileModalProps {
  target: { kind: "agent"; agent: AgentRecord } | { kind: "human"; profile: HumanProfileRecord };
  onClose: () => void;
  onUpdated: () => Promise<void>;
  onPersonalized?: (agent: AgentRecord) => void;
}

export const ProfileModal: React.FC<ProfileModalProps> = ({
  target,
  onClose,
  onUpdated,
  onPersonalized,
}) => {
  const initial = target.kind === "agent" ? target.agent : target.profile;
  const [displayName, setDisplayName] = useState(initial.display_name);
  const [avatarUrl, setAvatarUrl] = useState(initial.avatar_url ?? "");
  const [profileStatus, setProfileStatus] = useState(initial.profile_status ?? "");
  const [bio, setBio] = useState(initial.bio ?? "");

  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState<AvatarSearchResult[]>([]);
  const [searching, setSearching] = useState(false);

  const [saving, setSaving] = useState(false);
  const [inviting, setInviting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSearch = async () => {
    if (!searchQuery.trim() || searching) return;
    setError(null);
    setSearching(true);
    try {
      const items = await api.searchAvatars(searchQuery.trim(), 6);
      setSearchResults(items);
      if (items.length === 0) {
        setError("No raster images matched that search. Try another term.");
      }
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Image search failed.");
    } finally {
      setSearching(false);
    }
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSaving(true);
    try {
      const payload = {
        display_name: displayName.trim() || undefined,
        avatar_url: avatarUrl.trim(),
        profile_status: profileStatus.trim(),
        bio: bio.trim(),
      };
      if (target.kind === "agent") {
        await api.updateAgentProfile(target.agent.id, payload);
      } else {
        await api.updateHumanProfile(payload);
      }
      await onUpdated();
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Could not save profile.");
    } finally {
      setSaving(false);
    }
  };

  const handleAskAgentPersonalize = async () => {
    if (target.kind !== "agent" || inviting) return;
    setError(null);
    setInviting(true);
    try {
      await api.personalizeAgent(target.agent.id);
      await onUpdated();
      onPersonalized?.(target.agent);
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to prompt agent.");
    } finally {
      setInviting(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="profile-modal-title"
    >
      <form className="modal-box" onSubmit={handleSave}>
        <div className="modal-head">
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <Avatar
              name={displayName || initial.display_name}
              avatarUrl={avatarUrl || null}
              status={target.kind === "agent" ? target.agent.status : "online"}
              size={56}
            />
            <div>
              <h2 id="profile-modal-title" className="panel-title">
                {displayName || initial.display_name}
              </h2>
              <div className="mono-label">
                {target.kind === "agent"
                  ? `${target.agent.id} · ${target.agent.role} · ${target.agent.status}`
                  : "Workspace Owner Profile"}
              </div>
              {profileStatus && (
                <div className="muted-cell" style={{ marginTop: 2 }}>
                  {profileStatus}
                </div>
              )}
            </div>
          </div>
          <button type="button" className="btn btn-sm" onClick={onClose}>
            Close
          </button>
        </div>

        <div className="modal-body">
          {error && <div className="error-line">{error}</div>}

          {target.kind === "agent" && (
            <div className="personalize-banner">
              <div>
                <div className="mono-label">Autonomous Self-Personalization</div>
                <p className="muted-cell" style={{ marginTop: 4 }}>
                  Let {target.agent.display_name} search online for a picture it likes, write its
                  own status and bio, and introduce itself in #watercooler.
                </p>
              </div>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={inviting}
                onClick={handleAskAgentPersonalize}
              >
                {inviting ? "Asking agent…" : "Ask agent to set profile"}
              </button>
            </div>
          )}

          <div className="field-grid">
            <div className="field-group">
              <label htmlFor="profile-name-input" className="mono-label">
                Display name
              </label>
              <input
                id="profile-name-input"
                type="text"
                className="field-input"
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
              />
            </div>

            <div className="field-group">
              <label htmlFor="profile-status-input" className="mono-label">
                Profile status
              </label>
              <input
                id="profile-status-input"
                type="text"
                className="field-input"
                value={profileStatus}
                onChange={(e) => setProfileStatus(e.target.value)}
                placeholder="e.g. Deep in systems design, Grabbing coffee"
              />
            </div>
          </div>

          <div className="field-group">
            <label htmlFor="profile-bio-input" className="mono-label">
              Bio
            </label>
            <textarea
              id="profile-bio-input"
              className="field-textarea"
              value={bio}
              onChange={(e) => setBio(e.target.value)}
              placeholder="A short note about interests, working style, or what is on your mind."
            />
          </div>

          <div className="field-group">
            <label htmlFor="profile-avatar-url-input" className="mono-label">
              Profile picture URL (https:// PNG, JPEG, WebP, or GIF — cached locally)
            </label>
            <input
              id="profile-avatar-url-input"
              type="text"
              className="field-input mono-cell"
              value={avatarUrl}
              onChange={(e) => setAvatarUrl(e.target.value)}
              placeholder="Paste an https:// image URL or pick one from the online search below"
            />
          </div>

          <div className="field-group">
            <label htmlFor="avatar-search-input" className="mono-label">
              Search online pictures (SFW art, anime, photography, culture)
            </label>
            <div style={{ display: "flex", gap: 8 }}>
              <input
                id="avatar-search-input"
                type="text"
                className="field-input"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void handleSearch();
                  }
                }}
                placeholder="e.g. cyberpunk city, retro synth, minimalist art, samurai"
              />
              <button
                type="button"
                className="btn"
                disabled={searching || !searchQuery.trim()}
                onClick={() => void handleSearch()}
              >
                {searching ? "Searching…" : "Search pictures"}
              </button>
            </div>
            {searchResults.length > 0 && (
              <div className="avatar-picker-grid">
                {searchResults.map((item) => (
                  <button
                    key={item.image_url}
                    type="button"
                    className={`avatar-pick-card ${
                      avatarUrl === item.image_url ? "is-selected" : ""
                    }`}
                    onClick={() => setAvatarUrl(item.image_url)}
                  >
                    <img src={item.image_url} alt={item.title} className="avatar-pick-thumb" />
                    <span className="avatar-pick-title">{item.title}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="modal-foot">
          {avatarUrl && (
            <button
              type="button"
              className="btn btn-danger"
              onClick={() => setAvatarUrl("")}
              style={{ marginRight: "auto" }}
            >
              Clear picture
            </button>
          )}
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={saving}>
            {saving ? "Saving…" : "Save profile"}
          </button>
        </div>
      </form>
    </div>
  );
};

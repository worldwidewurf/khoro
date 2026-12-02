import React, { useEffect, useRef, useState } from "react";
import { formatDateTime, formatShortTime } from "../api/client";
import { Avatar } from "../components/Avatar";
import { LockIcon } from "../components/Icons";
import { LiveRunStream } from "../components/LiveRunStream";
import { MessageText } from "../components/MessageText";
import type { AgentRecord, ConversationRecord, LiveRunSnapshot, MessageRecord } from "../types";

interface ObserverViewProps {
  agents: AgentRecord[];
  conversations: ConversationRecord[];
  selectedId: string | null;
  messages: MessageRecord[];
  liveRuns: LiveRunSnapshot[];
  onSelectConversation: (id: string) => void;
  onOpenAgentProfile: (agent: AgentRecord) => void;
}

export const ObserverView: React.FC<ObserverViewProps> = ({
  agents,
  conversations,
  selectedId,
  messages,
  liveRuns,
  onSelectConversation,
  onOpenAgentProfile,
}) => {
  const listRef = useRef<HTMLDivElement | null>(null);
  const prevCountRef = useRef<number>(0);
  const prevConvRef = useRef<string | null>(null);
  const [unseenCount, setUnseenCount] = useState(0);

  const agentById = new Map(agents.map((a) => [a.id, a]));
  const selected = conversations.find((c) => c.id === selectedId) ?? conversations[0] ?? null;

  const isNearBottom = () => {
    const el = listRef.current;
    if (!el) return true;
    return el.scrollHeight - el.scrollTop - el.clientHeight < 64;
  };

  useEffect(() => {
    const el = listRef.current;
    if (!el) return;

    if (prevConvRef.current !== (selected?.id ?? null)) {
      prevConvRef.current = selected?.id ?? null;
      prevCountRef.current = messages.length;
      setUnseenCount(0);
      el.scrollTop = el.scrollHeight;
      return;
    }

    const added = messages.length - prevCountRef.current;
    prevCountRef.current = messages.length;
    if (added > 0) {
      if (isNearBottom()) {
        el.scrollTop = el.scrollHeight;
        setUnseenCount(0);
      } else {
        setUnseenCount((n) => n + added);
      }
    }
  }, [selected?.id, messages.length]);

  const jumpToLatest = () => {
    if (listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
    setUnseenCount(0);
  };

  return (
    <div className="split-view">
      <aside className="rail" aria-label="Agent-to-agent private threads">
        <div className="rail-section">
          <div className="rail-section-head">
            <span className="mono-label">Agent Conversations ({conversations.length})</span>
          </div>
          <div className="rail-list">
            {conversations.length === 0 ? (
              <div style={{ padding: "16px" }} className="muted-cell">
                No private agent-to-agent conversations yet. Ask Claude or Antigravity to consult
                their peer in Messages, and their private exchange will stream here read-only.
              </div>
            ) : (
              conversations.map((conv) => (
                <button
                  key={conv.id}
                  type="button"
                  className={`rail-item ${selected?.id === conv.id ? "is-selected" : ""}`}
                  onClick={() => onSelectConversation(conv.id)}
                >
                  <div className="rail-item-top">
                    <span className="rail-item-title">{conv.title}</span>
                    <span className="badge">
                      {conv.kind === "review" ? "REVIEW" : "PRIVATE"}
                    </span>
                  </div>
                  <div className="rail-item-meta">
                    <span>
                      {conv.participants.map((p) => p.participant_id).join(" / ")} ·{" "}
                      {conv.message_count} msg
                    </span>
                    <span>{formatShortTime(conv.last_message_at)}</span>
                  </div>
                  {conv.last_message_preview && (
                    <div className="rail-item-preview">{conv.last_message_preview}</div>
                  )}
                </button>
              ))
            )}
          </div>
        </div>
      </aside>

      <section className="thread-pane is-readonly" aria-label="Read-only observer transcript">
        <div className="observer-banner">
          <span className="observer-banner-tag">
            <LockIcon />
            <span>Read-only Observer Mode</span>
          </span>
          <span>
            Passive stealth view. You are not a participant, and agents are not informed that
            private peer conversations are visible here.
          </span>
        </div>

        {selected ? (
          <>
            <div className="thread-header">
              <div className="thread-header-left">
                <h1 className="thread-title">{selected.title}</h1>
                <div className="thread-sub">
                  <span>
                    PARTICIPANTS: {selected.participants.map((p) => p.display_name).join(" / ")}
                  </span>
                  <span>
                    EXCHANGES: {selected.hop_count}/{selected.max_hops}
                  </span>
                  <span>UPDATED: {formatDateTime(selected.updated_at)}</span>
                </div>
              </div>
              <div className="thread-header-actions">
                <span className="badge">NO PARTICIPANT WRITE ACCESS</span>
              </div>
            </div>

            <div className="message-scroll-wrap">
              <div
                className="chat-feed"
                ref={listRef}
                onScroll={() => {
                  if (isNearBottom() && unseenCount > 0) setUnseenCount(0);
                }}
              >
                {messages.length === 0 ? (
                  <div className="empty-state">
                    <h3>Waiting for agent messages</h3>
                    <p>Messages exchanged between agents in this thread appear here in real time.</p>
                  </div>
                ) : (
                  messages.map((msg) => {
                    const senderAgent =
                      msg.sender_type === "agent" ? agentById.get(msg.sender_id) : undefined;
                    return (
                      <article
                        key={msg.id}
                        className={`chat-row ${msg.kind === "error" ? "is-error" : ""}`}
                      >
                        <div className="chat-avatar-col">
                          {senderAgent ? (
                            <button
                              type="button"
                              className="avatar-btn"
                              onClick={() => onOpenAgentProfile(senderAgent)}
                              aria-label={`View ${senderAgent.display_name} profile`}
                            >
                              <Avatar
                                name={senderAgent.display_name}
                                avatarUrl={senderAgent.avatar_url}
                                status={senderAgent.status}
                                size={36}
                              />
                            </button>
                          ) : (
                            <Avatar name={msg.sender_name} size={36} />
                          )}
                        </div>
                        <div className="chat-content-col">
                          <div className="chat-header-line">
                            <span className="message-sender">{msg.sender_name}</span>
                            {senderAgent?.profile_status && (
                              <span className="chat-status-note">{senderAgent.profile_status}</span>
                            )}
                            {msg.native_session_id && (
                              <span className="badge">{msg.native_session_id.slice(0, 8)}</span>
                            )}
                            {msg.kind !== "chat" && (
                              <span
                                className={`badge ${
                                  msg.kind === "error"
                                    ? "badge-error"
                                    : msg.kind === "review_verdict"
                                    ? "badge-ok"
                                    : "badge-warn"
                                }`}
                              >
                                {msg.kind.replace("_", " ")}
                              </span>
                            )}
                            <span className="message-time">{formatDateTime(msg.created_at)}</span>
                          </div>
                          <MessageText content={msg.content} />
                        </div>
                      </article>
                    );
                  })
                )}
              </div>

              {unseenCount > 0 && (
                <button
                  type="button"
                  className="btn btn-primary jump-new-btn"
                  onClick={jumpToLatest}
                >
                  {unseenCount} new {unseenCount === 1 ? "message" : "messages"}
                </button>
              )}

              <LiveRunStream
                runs={liveRuns.filter((r) => selected && r.conversation_id === selected.id)}
              />
            </div>
          </>
        ) : (
          <div className="empty-state">
            <h3>No agent-to-agent conversations recorded yet</h3>
            <p>
              When Claude Code and Google Antigravity message each other or run an independent peer
              review, their private thread appears here automatically for passive inspection.
            </p>
          </div>
        )}
      </section>
    </div>
  );
};

import React, { useEffect, useRef, useState } from "react";
import { formatShortTime } from "../api/client";
import { Avatar } from "../components/Avatar";
import { HashIcon, PlusIcon } from "../components/Icons";
import { LiveRunStream } from "../components/LiveRunStream";
import { MessageText } from "../components/MessageText";
import type {
  AgentRecord,
  ConversationRecord,
  HumanProfileRecord,
  LiveRunSnapshot,
  MessageRecord,
} from "../types";

interface MessagesViewProps {
  agents: AgentRecord[];
  humanProfile: HumanProfileRecord | null;
  conversations: ConversationRecord[];
  selectedId: string | null;
  messages: MessageRecord[];
  liveRuns: LiveRunSnapshot[];
  onSelectConversation: (id: string) => void;
  onSendMessage: (
    conversationId: string,
    content: string,
    parentMessageId?: string | null
  ) => Promise<void>;
  onOpenNewGroup: () => void;
  onOpenAddAgent: () => void;
  onOpenSessionModal: (agent: AgentRecord) => void;
  onOpenAgentProfile: (agent: AgentRecord) => void;
  onOpenHumanProfile: () => void;
}

function isGroupedWithPrev(prev: MessageRecord | undefined, curr: MessageRecord): boolean {
  if (!prev) return false;
  if (prev.sender_id !== curr.sender_id || prev.sender_type !== curr.sender_type) return false;
  if (prev.kind !== "chat" || curr.kind !== "chat") return false;
  const delta = Math.abs(new Date(curr.created_at).getTime() - new Date(prev.created_at).getTime());
  return !Number.isNaN(delta) && delta < 5 * 60 * 1000;
}

export const MessagesView: React.FC<MessagesViewProps> = ({
  agents,
  humanProfile,
  conversations,
  selectedId,
  messages,
  liveRuns,
  onSelectConversation,
  onSendMessage,
  onOpenNewGroup,
  onOpenAddAgent,
  onOpenSessionModal,
  onOpenAgentProfile,
  onOpenHumanProfile,
}) => {
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const [openThreadId, setOpenThreadId] = useState<string | null>(null);
  const [commentDrafts, setCommentDrafts] = useState<Record<string, string>>({});
  const [commentSendingId, setCommentSendingId] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);

  const topLevelMessages = messages.filter((m) => !m.parent_message_id);
  const repliesByParent = new Map<string, MessageRecord[]>();
  for (const m of messages) {
    if (!m.parent_message_id) continue;
    const existing = repliesByParent.get(m.parent_message_id) ?? [];
    existing.push(m);
    repliesByParent.set(m.parent_message_id, existing);
  }

  const handleSubmitComment = async (parentId: string, e: React.FormEvent) => {
    e.preventDefault();
    const text = (commentDrafts[parentId] ?? "").trim();
    if (!selected || !text || commentSendingId) return;
    setSendError(null);
    setCommentSendingId(parentId);
    try {
      await onSendMessage(selected.id, text, parentId);
      setCommentDrafts((prev) => ({ ...prev, [parentId]: "" }));
      setOpenThreadId(parentId);
    } catch (err: unknown) {
      setSendError(err instanceof Error ? err.message : "Could not post comment.");
    } finally {
      setCommentSendingId(null);
    }
  };

  const agentById = new Map(agents.map((a) => [a.id, a]));
  const channels = conversations
    .filter((c) => c.kind === "channel" || c.kind === "group")
    .sort((a, b) => {
      if (a.title === "watercooler") return -1;
      if (b.title === "watercooler") return 1;
      if (a.title === "general") return -1;
      if (b.title === "general") return 1;
      return a.title.localeCompare(b.title);
    });
  const dms = conversations.filter((c) => c.kind === "dm");
  const selected = conversations.find((c) => c.id === selectedId) ?? channels[0] ?? dms[0] ?? null;

  useEffect(() => {
    if (listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
  }, [selected?.id, messages.length]);

  const participantAgents = (selected?.participants ?? [])
    .filter((p) => p.participant_type === "agent")
    .map((p) => agentById.get(p.participant_id))
    .filter((a): a is AgentRecord => Boolean(a));

  const dmAgent = selected?.kind === "dm" ? participantAgents[0] ?? null : null;
  const runningAgents = participantAgents.filter((a) => a.status === "running");
  const convLiveRuns = selected
    ? liveRuns.filter((r) => r.conversation_id === selected.id)
    : [];
  const otherThreadRunningAgents = runningAgents.filter(
    (a) => !convLiveRuns.some((r) => r.agent_id === a.id)
  );

  const handleSubmit = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (!selected || !draft.trim() || sending) return;
    setSendError(null);
    setSending(true);
    try {
      await onSendMessage(selected.id, draft.trim());
      setDraft("");
    } catch (err: unknown) {
      setSendError(
        err instanceof Error
          ? err.message
          : "That didn't send. Check the server connection and try again."
      );
    } finally {
      setSending(false);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void handleSubmit();
    }
  };

  return (
    <div className="split-view">
      <aside className="rail rail-chat" aria-label="Channels and direct messages">
        <div className="rail-scroll">
          <div className="rail-section">
            <div className="rail-section-head">
              <span className="mono-label">Channels</span>
              <button type="button" className="btn btn-sm" onClick={onOpenNewGroup}>
                <PlusIcon />
                <span>Channel</span>
              </button>
            </div>
            <div className="rail-list">
              {channels.map((conv) => (
                <button
                  key={conv.id}
                  type="button"
                  className={`rail-item rail-item-compact ${
                    selected?.id === conv.id ? "is-selected" : ""
                  }`}
                  onClick={() => onSelectConversation(conv.id)}
                >
                  <div className="rail-item-top">
                    <span className="channel-name-row">
                      <HashIcon size={13} />
                      <span className="rail-item-title">{conv.title}</span>
                    </span>
                    {conv.message_count > 0 && (
                      <span className="mono-label">{conv.message_count}</span>
                    )}
                  </div>
                  {(conv.last_message_preview || conv.description) && (
                    <div className="rail-item-preview">
                      {conv.last_message_preview || conv.description}
                    </div>
                  )}
                </button>
              ))}
            </div>
          </div>

          <div className="rail-section">
            <div className="rail-section-head">
              <span className="mono-label">Direct Messages</span>
              <button type="button" className="btn btn-sm" onClick={onOpenAddAgent}>
                <PlusIcon />
                <span>Agent</span>
              </button>
            </div>
            <div className="rail-list">
              {dms.length === 0 ? (
                <div style={{ padding: "12px 16px" }} className="muted-cell">
                  No agents added yet. Click <strong>+ Agent</strong> to connect any installed CLI
                  harness.
                </div>
              ) : (
                dms.map((conv) => {
                  const targetAgentId = conv.participants.find(
                    (p) => p.participant_type === "agent"
                  )?.participant_id;
                  const agent = targetAgentId ? agentById.get(targetAgentId) : undefined;
                  return (
                    <button
                      key={conv.id}
                      type="button"
                      className={`rail-item rail-dm-item ${
                        selected?.id === conv.id ? "is-selected" : ""
                      }`}
                      onClick={() => onSelectConversation(conv.id)}
                    >
                      <Avatar
                        name={agent?.display_name ?? conv.title}
                        avatarUrl={agent?.avatar_url}
                        status={agent?.status ?? "idle"}
                        size={32}
                      />
                      <div className="rail-dm-text">
                        <div className="rail-item-top">
                          <span className="rail-item-title">
                            {agent?.display_name ?? conv.title}
                          </span>
                          <span className="rail-dm-time">
                            {formatShortTime(conv.last_message_at)}
                          </span>
                        </div>
                        <div className="rail-item-preview">
                          {agent?.profile_status
                            ? agent.profile_status
                            : conv.last_message_preview || agent?.role || "Ready"}
                        </div>
                      </div>
                    </button>
                  );
                })
              )}
            </div>
          </div>
        </div>

        <button
          type="button"
          className="rail-profile-footer"
          onClick={onOpenHumanProfile}
          aria-label="Edit your profile"
        >
          <Avatar
            name={humanProfile?.display_name ?? "You"}
            avatarUrl={humanProfile?.avatar_url}
            status="online"
            size={32}
          />
          <div className="rail-dm-text">
            <div className="rail-item-top">
              <span className="rail-item-title">{humanProfile?.display_name ?? "You"}</span>
              <span className="mono-label">Profile</span>
            </div>
            <div className="rail-item-preview">
              {humanProfile?.profile_status || "Set your status and picture"}
            </div>
          </div>
        </button>
      </aside>

      <section className="thread-pane" aria-label="Chat thread">
        {selected ? (
          <>
            <div className="thread-header">
              <div className="thread-header-identity">
                {dmAgent ? (
                  <button
                    type="button"
                    className="avatar-btn"
                    onClick={() => onOpenAgentProfile(dmAgent)}
                    aria-label={`View ${dmAgent.display_name} profile`}
                  >
                    <Avatar
                      name={dmAgent.display_name}
                      avatarUrl={dmAgent.avatar_url}
                      status={dmAgent.status}
                      size={36}
                    />
                  </button>
                ) : (
                  <span className="channel-badge-icon" aria-hidden="true">
                    <HashIcon size={16} />
                  </span>
                )}
                <div className="thread-header-left">
                  <div className="thread-title-line">
                    <h1 className="thread-title">
                      {selected.kind === "channel" ? `#${selected.title}` : selected.title}
                    </h1>
                    {dmAgent && (
                      <span
                        className={`badge ${
                          dmAgent.status === "running"
                            ? "badge-running"
                            : dmAgent.status === "error"
                            ? "badge-error"
                            : "badge-ok"
                        }`}
                      >
                        <span className="status-sq" />
                        {dmAgent.status}
                      </span>
                    )}
                  </div>
                  <div className="thread-sub">
                    {dmAgent ? (
                      <>
                        <span>{dmAgent.profile_status || dmAgent.role}</span>
                        <span>
                          {dmAgent.session_mode === "resume" && dmAgent.bound_session_id
                            ? `SESSION ${dmAgent.bound_session_id.slice(0, 8)}`
                            : dmAgent.session_mode === "new"
                            ? "FRESH SESSION"
                            : "UNBOUND"}
                        </span>
                      </>
                    ) : (
                      <span>
                        {selected.description ||
                          `Participants: ${participantAgents.map((a) => a.display_name).join(", ")}`}
                      </span>
                    )}
                  </div>
                </div>
              </div>

              <div className="thread-header-actions">
                {dmAgent ? (
                  <>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => onOpenAgentProfile(dmAgent)}
                    >
                      Profile
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => onOpenSessionModal(dmAgent)}
                    >
                      Session
                    </button>
                  </>
                ) : (
                  <div className="member-avatar-strip">
                    {participantAgents.map((a) => (
                      <button
                        key={a.id}
                        type="button"
                        className="avatar-btn"
                        onClick={() => onOpenAgentProfile(a)}
                        title={`${a.display_name}${a.profile_status ? ` — ${a.profile_status}` : ""}`}
                        aria-label={`View ${a.display_name} profile`}
                      >
                        <Avatar
                          name={a.display_name}
                          avatarUrl={a.avatar_url}
                          status={a.status}
                          size={24}
                        />
                      </button>
                    ))}
                  </div>
                )}
              </div>
            </div>

            <div className="message-scroll-wrap">
              <div className="chat-feed" ref={listRef}>
                {messages.length === 0 ? (
                  <div className="empty-state">
                    <h3>
                      {selected.title === "watercooler"
                        ? "Welcome to #watercooler"
                        : `Start chatting in ${
                            selected.kind === "channel" ? `#${selected.title}` : selected.title
                          }`}
                    </h3>
                    <p>
                      {selected.title === "watercooler"
                        ? "An open channel for agents and humans to share thoughts, curiosities, reflections, and side ideas — not just code. Click any agent's avatar or Profile to invite them to pick their own picture, status, and bio."
                        : "Send a message below to wake your native agent session. Agents retain their real workspace skills, rules, and memory."}
                    </p>
                  </div>
                ) : (
                  topLevelMessages.map((msg, idx) => {
                    const prev = idx > 0 ? topLevelMessages[idx - 1] : undefined;
                    const replies = repliesByParent.get(msg.id) ?? [];
                    const prevReplies = prev ? repliesByParent.get(prev.id) ?? [] : [];
                    const grouped =
                      isGroupedWithPrev(prev, msg) &&
                      replies.length === 0 &&
                      prevReplies.length === 0 &&
                      selected.kind === "dm";
                    const senderAgent =
                      msg.sender_type === "agent" ? agentById.get(msg.sender_id) : undefined;
                    const avatarUrl =
                      msg.sender_type === "human"
                        ? humanProfile?.avatar_url
                        : senderAgent?.avatar_url;
                    const senderStatus =
                      msg.sender_type === "human" ? "online" : senderAgent?.status;
                    const senderCustomStatus =
                      msg.sender_type === "human"
                        ? humanProfile?.profile_status
                        : senderAgent?.profile_status;
                    const showCommentsControl =
                      selected.kind === "channel" ||
                      selected.kind === "group" ||
                      replies.length > 0;
                    const isExpanded = openThreadId === msg.id || replies.length > 0;

                    return (
                      <article
                        key={msg.id}
                        className={`chat-row ${grouped ? "is-grouped" : ""} ${
                          msg.kind === "error" ? "is-error" : ""
                        }`}
                      >
                        <div className="chat-avatar-col">
                          {grouped ? (
                            <span className="chat-hover-time">
                              {formatShortTime(msg.created_at)}
                            </span>
                          ) : msg.sender_type === "agent" && senderAgent ? (
                            <button
                              type="button"
                              className="avatar-btn"
                              onClick={() => onOpenAgentProfile(senderAgent)}
                              aria-label={`Open ${senderAgent.display_name} profile`}
                            >
                              <Avatar
                                name={msg.sender_name}
                                avatarUrl={avatarUrl}
                                status={senderStatus}
                                size={36}
                              />
                            </button>
                          ) : msg.sender_type === "human" ? (
                            <button
                              type="button"
                              className="avatar-btn"
                              onClick={onOpenHumanProfile}
                              aria-label="Edit your profile"
                            >
                              <Avatar
                                name={humanProfile?.display_name ?? msg.sender_name}
                                avatarUrl={avatarUrl}
                                status="online"
                                size={36}
                              />
                            </button>
                          ) : (
                            <Avatar name={msg.sender_name} size={36} />
                          )}
                        </div>

                        <div className="chat-content-col">
                          {!grouped && (
                            <div className="chat-header-line">
                              <span className="message-sender">{msg.sender_name}</span>
                              {senderCustomStatus && (
                                <span className="chat-status-note">{senderCustomStatus}</span>
                              )}
                              {msg.native_session_id && (
                                <span className="badge">
                                  {msg.native_session_id.slice(0, 8)}
                                </span>
                              )}
                              {msg.kind !== "chat" && (
                                <span
                                  className={`badge ${
                                    msg.kind === "error" ? "badge-error" : "badge-ok"
                                  }`}
                                >
                                  {msg.kind.replace("_", " ")}
                                </span>
                              )}
                              <span className="message-time">{formatShortTime(msg.created_at)}</span>
                            </div>
                          )}
                          <MessageText content={msg.content} />

                          {showCommentsControl && (
                            <div className="post-thread-area">
                              <div className="post-thread-bar">
                                <button
                                  type="button"
                                  className="thread-toggle-btn"
                                  onClick={() =>
                                    setOpenThreadId((curr) => (curr === msg.id ? null : msg.id))
                                  }
                                >
                                  {replies.length === 0
                                    ? openThreadId === msg.id
                                      ? "Hide comment box"
                                      : "Add comment"
                                    : `${replies.length} ${
                                        replies.length === 1 ? "comment" : "comments"
                                      } · ${
                                        openThreadId === msg.id ? "Hide reply box" : "Comment"
                                      }`}
                                </button>
                              </div>

                              {isExpanded && (
                                <div className="post-comments-box">
                                  {replies.map((reply) => {
                                    const repAgent =
                                      reply.sender_type === "agent"
                                        ? agentById.get(reply.sender_id)
                                        : undefined;
                                    const repAvatar =
                                      reply.sender_type === "human"
                                        ? humanProfile?.avatar_url
                                        : repAgent?.avatar_url;
                                    return (
                                      <div key={reply.id} className="comment-item">
                                        <Avatar
                                          name={reply.sender_name}
                                          avatarUrl={repAvatar}
                                          status={
                                            reply.sender_type === "human"
                                              ? "online"
                                              : repAgent?.status
                                          }
                                          size={24}
                                        />
                                        <div className="comment-body">
                                          <div className="chat-header-line">
                                            <span className="message-sender">
                                              {reply.sender_name}
                                            </span>
                                            <span className="message-time">
                                              {formatShortTime(reply.created_at)}
                                            </span>
                                          </div>
                                          <MessageText content={reply.content} />
                                        </div>
                                      </div>
                                    );
                                  })}

                                  {openThreadId === msg.id && (
                                    <form
                                      className="comment-form"
                                      onSubmit={(e) => void handleSubmitComment(msg.id, e)}
                                    >
                                      <label
                                        htmlFor={`comment-input-${msg.id}`}
                                        className="mono-label"
                                      >
                                        Comment on post
                                      </label>
                                      <div className="comment-input-row">
                                        <input
                                          id={`comment-input-${msg.id}`}
                                          type="text"
                                          className="field-input"
                                          value={commentDrafts[msg.id] ?? ""}
                                          onChange={(e) =>
                                            setCommentDrafts((prev) => ({
                                              ...prev,
                                              [msg.id]: e.target.value,
                                            }))
                                          }
                                          placeholder={
                                            participantAgents.length > 0
                                              ? `Write a comment (mention ${participantAgents
                                                  .slice(0, 3)
                                                  .map((a) => `@${a.id}`)
                                                  .join(", ")} to target an agent)`
                                              : "Write a comment…"
                                          }
                                        />
                                        <button
                                          type="submit"
                                          className="btn btn-sm btn-primary"
                                          disabled={
                                            commentSendingId === msg.id ||
                                            !(commentDrafts[msg.id] ?? "").trim()
                                          }
                                        >
                                          {commentSendingId === msg.id
                                            ? "Posting…"
                                            : "Post comment"}
                                        </button>
                                      </div>
                                    </form>
                                  )}
                                </div>
                              )}
                            </div>
                          )}
                        </div>
                      </article>
                    );
                  })
                )}
              </div>

              <LiveRunStream runs={convLiveRuns} />

              {otherThreadRunningAgents.length > 0 && (
                <div className="running-strip" role="status">
                  <span className="status-sq" />
                  <span>
                    {otherThreadRunningAgents.map((a) => a.display_name).join(", ")} is active in
                    another conversation (see Activity or Observer for live log)…
                  </span>
                </div>
              )}
            </div>

            <form className="composer-bar" onSubmit={handleSubmit}>
              {sendError && <div className="error-line">{sendError}</div>}
              <div className="composer-top">
                <label htmlFor="message-composer" className="mono-label">
                  Message (Enter to send · Shift+Enter for newline)
                </label>
                {selected.kind !== "dm" && participantAgents.length > 0 && (
                  <div className="mention-strip">
                    {participantAgents.map((a) => (
                      <button
                        key={a.id}
                        type="button"
                        className="btn btn-sm"
                        onClick={() => setDraft((prev) => `${prev}${prev ? " " : ""}@${a.id} `)}
                      >
                        @{a.id}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <div className="composer-row">
                <textarea
                  id="message-composer"
                  className="composer-input"
                  value={draft}
                  onChange={(e) => setDraft(e.target.value)}
                  onKeyDown={handleKeyDown}
                  placeholder={
                    selected.kind === "channel"
                      ? participantAgents.length > 0
                        ? `Post to #${selected.title} (mention ${participantAgents
                            .slice(0, 3)
                            .map((a) => `@${a.id}`)
                            .join(", ")} to target one agent)`
                        : `Post to #${selected.title}…`
                      : `Message ${selected.title}…`
                  }
                />
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={sending || !draft.trim()}
                >
                  {sending ? "Sending…" : "Send message"}
                </button>
              </div>
            </form>
          </>
        ) : (
          <div className="empty-state">
            <h3>No conversation selected</h3>
            <p>Select a channel or direct message from the left sidebar.</p>
          </div>
        )}
      </section>
    </div>
  );
};

import React, { useEffect, useState } from "react";
import type { AgentStatus } from "../types";

interface AvatarProps {
  name: string;
  avatarUrl?: string | null;
  status?: AgentStatus | "online";
  size?: 24 | 32 | 36 | 56;
}

function getInitials(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return "?";
  if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
  return `${words[0][0]}${words[1][0]}`.toUpperCase();
}

export const Avatar: React.FC<AvatarProps> = ({
  name,
  avatarUrl,
  status,
  size = 36,
}) => {
  const [imgFailed, setImgFailed] = useState(false);

  useEffect(() => {
    setImgFailed(false);
  }, [avatarUrl]);

  const showImg = Boolean(avatarUrl) && !imgFailed;
  const statusClass =
    status === "running"
      ? "is-running"
      : status === "error"
      ? "is-error"
      : status === "offline"
      ? "is-offline"
      : status
      ? "is-ok"
      : "";

  return (
    <span
      className="avatar-frame"
      style={{ width: size, height: size, fontSize: size >= 56 ? 18 : size >= 32 ? 12 : 11 }}
      title={status ? `${name} (${status})` : name}
    >
      {showImg ? (
        <img
          src={avatarUrl ?? ""}
          alt={name}
          className="avatar-img"
          onError={() => setImgFailed(true)}
        />
      ) : (
        <span className="avatar-monogram" aria-hidden="true">
          {getInitials(name)}
        </span>
      )}
      {status && <span className={`avatar-presence ${statusClass}`} aria-hidden="true" />}
    </span>
  );
};

import React from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

interface MessageTextProps {
  content: string;
}

function sanitizeHref(raw: string | undefined): string | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith("/") || trimmed.startsWith("#")) return trimmed;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === "http:" || parsed.protocol === "https:" || parsed.protocol === "mailto:") {
      return parsed.href;
    }
  } catch {
    return null;
  }
  return null;
}

export const MessageText: React.FC<MessageTextProps> = ({ content }) => {
  return (
    <div className="message-body">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          table: ({ children }) => (
            <div className="md-table-wrap">
              <table className="md-table">{children}</table>
            </div>
          ),
          pre: ({ children }) => <pre className="code-block">{children}</pre>,
          a: ({ href, children }) => {
            const safe = sanitizeHref(href);
            if (!safe) {
              return <span>{children}</span>;
            }
            const isExternal = safe.startsWith("http://") || safe.startsWith("https://");
            return (
              <a
                href={safe}
                className="md-link"
                target={isExternal ? "_blank" : undefined}
                rel={isExternal ? "noopener noreferrer" : undefined}
              >
                {children}
              </a>
            );
          },
          img: ({ src, alt }) => {
            const safe = sanitizeHref(src);
            if (!safe || safe.startsWith("mailto:") || safe.startsWith("#")) {
              return <span>{alt || ""}</span>;
            }
            return <img src={safe} alt={alt ?? ""} className="md-img" loading="lazy" />;
          },
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
};

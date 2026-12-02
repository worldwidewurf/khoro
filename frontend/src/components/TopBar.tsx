import React from "react";
import type { ActiveView } from "../types";
import { ActivityIcon, EyeIcon, MaanoMark, MessageIcon, ThemeIcon } from "./Icons";

interface TopBarProps {
  activeView: ActiveView;
  onSelectView: (view: ActiveView) => void;
  observerCount: number;
  runningCount: number;
  errorCount: number;
  theme: "dark" | "light";
  onToggleTheme: () => void;
}

export const TopBar: React.FC<TopBarProps> = ({
  activeView,
  onSelectView,
  observerCount,
  runningCount,
  errorCount,
  theme,
  onToggleTheme,
}) => {
  return (
    <header className="topbar">
      <div className="brand-lockup">
        <MaanoMark size={20} />
        <span className="brand-name">Khoro</span>
        <span className="brand-sep">/ MAANO</span>
      </div>

      <nav className="nav-tabs" aria-label="Primary views">
        <button
          type="button"
          className={`nav-tab ${activeView === "messages" ? "is-active" : ""}`}
          onClick={() => onSelectView("messages")}
        >
          <MessageIcon />
          <span>Messages</span>
        </button>

        <button
          type="button"
          className={`nav-tab ${activeView === "observer" ? "is-active" : ""}`}
          onClick={() => onSelectView("observer")}
        >
          <EyeIcon />
          <span>Observer</span>
          {observerCount > 0 && <span className="nav-count">{observerCount}</span>}
        </button>

        <button
          type="button"
          className={`nav-tab ${activeView === "activity" ? "is-active" : ""}`}
          onClick={() => onSelectView("activity")}
        >
          <ActivityIcon />
          <span>Activity</span>
          {(runningCount > 0 || errorCount > 0) && (
            <span className="nav-count">
              {errorCount > 0 ? `${errorCount} ERR` : `${runningCount} RUN`}
            </span>
          )}
        </button>
      </nav>

      <div className="topbar-actions">
        <button type="button" className="btn btn-sm" onClick={onToggleTheme}>
          <ThemeIcon />
          <span>{theme === "dark" ? "Light" : "Dark"}</span>
        </button>
      </div>
    </header>
  );
};

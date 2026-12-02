import React, { useEffect, useRef, useState } from "react";
import type { LiveRunSnapshot, RunProgressItem } from "../types";

interface LiveRunStreamProps {
  runs: LiveRunSnapshot[];
  defaultExpanded?: boolean;
}

function formatElapsed(startIso: string, nowMs: number): string {
  const start = Date.parse(startIso);
  if (Number.isNaN(start)) return "00:00";
  const secs = Math.max(0, Math.floor((nowMs - start) / 1000));
  const mins = Math.floor(secs / 60);
  const rem = secs % 60;
  return `${String(mins).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
}

function secondsSince(iso: string, nowMs: number): number {
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return 0;
  return Math.max(0, Math.floor((nowMs - ts) / 1000));
}

function formatStepClock(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "--:--:--";
  return d.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

function kindLabel(item: RunProgressItem): string {
  if (item.tool_name) return item.tool_name.slice(0, 8).toUpperCase();
  if (item.kind === "thinking") return "THINK";
  if (item.kind === "text") return "NOTE";
  if (item.kind === "error") return "ERROR";
  if (item.kind === "init") return "START";
  return "STEP";
}

export const LiveRunStream: React.FC<LiveRunStreamProps> = ({ runs, defaultExpanded = true }) => {
  const [expandedMap, setExpandedMap] = useState<Record<string, boolean>>({});
  const [nowMs, setNowMs] = useState(() => Date.now());
  const logRefs = useRef<Record<string, HTMLDivElement | null>>({});

  useEffect(() => {
    if (runs.length === 0) return;
    setNowMs(Date.now());
    const id = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [runs.length]);

  useEffect(() => {
    for (const run of runs) {
      const el = logRefs.current[run.run_id];
      if (el) {
        el.scrollTop = el.scrollHeight;
      }
    }
  }, [runs]);

  if (runs.length === 0) return null;

  return (
    <div className="stream-stack" role="status" aria-label="Active agent progress">
      {runs.map((run) => {
        const expanded = expandedMap[run.run_id] ?? defaultExpanded;
        const idleSecs = secondsSince(run.last_event_at, nowMs);
        const quietLong = idleSecs >= 60;

        return (
          <div key={run.run_id} className="stream-panel">
            <div className="stream-head">
              <div className="stream-head-main">
                <span className="status-sq stream-sq" />
                <strong className="stream-agent">{run.agent_name}</strong>
                <span className="stream-summary" title={run.current_summary}>
                  {run.current_summary}
                </span>
              </div>
              <div className="stream-head-meta">
                <span className="mono-label">{formatElapsed(run.started_at, nowMs)}</span>
                <span className="mono-label">
                  {run.step_count} {run.step_count === 1 ? "step" : "steps"}
                </span>
                <span className={`mono-label ${quietLong ? "stream-quiet-warn" : ""}`}>
                  {idleSecs < 2 ? "active" : `${idleSecs}s ago`}
                </span>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() =>
                    setExpandedMap((prev) => ({ ...prev, [run.run_id]: !expanded }))
                  }
                >
                  {expanded ? "Hide log" : "Show log"}
                </button>
              </div>
            </div>

            {expanded && (
              <div
                className="stream-log"
                ref={(node) => {
                  logRefs.current[run.run_id] = node;
                }}
              >
                {run.events.map((evt, idx) => (
                  <div
                    key={`${run.run_id}-${idx}-${evt.timestamp}`}
                    className={`stream-line ${evt.kind === "error" ? "is-error" : ""}`}
                  >
                    <span className="stream-time">{formatStepClock(evt.timestamp)}</span>
                    <span className={`stream-kind is-${evt.kind}`}>{kindLabel(evt)}</span>
                    <span className="stream-text" title={evt.detail ?? evt.summary}>
                      {evt.summary}
                      {evt.detail ? ` — ${evt.detail}` : ""}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
};

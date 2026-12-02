"""Pluggable native coding-agent adapter interface and registry."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, Protocol

from ws_team.models import AdapterHealth, DiscoveredSession, PermissionMode

STREAM_READER_LIMIT = 16 * 1024 * 1024
ProgressKind = Literal["init", "thinking", "tool", "tool_done", "text", "error"]


def short_path(raw: str) -> str:
    parts = [p for p in raw.replace("\\", "/").split("/") if p]
    if len(parts) <= 3:
        return raw
    return "…/" + "/".join(parts[-3:])


async def stream_process_output(
    proc: asyncio.subprocess.Process,
    *,
    line_parser: Callable[[str], list[RunProgressEvent]],
    on_progress: Callable[[RunProgressEvent], None] | None,
) -> tuple[str, str]:
    assert proc.stdout is not None and proc.stderr is not None
    stderr_task = asyncio.create_task(proc.stderr.read())
    lines: list[str] = []
    last_kind: str | None = None
    try:
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            decoded = raw.decode("utf-8", errors="replace")
            lines.append(decoded)
            if on_progress is not None:
                for evt in line_parser(decoded):
                    if evt.kind == "thinking" and last_kind == "thinking":
                        continue
                    last_kind = evt.kind
                    with contextlib.suppress(Exception):
                        on_progress(evt)
        stderr_b = await stderr_task
        await proc.wait()
        return "".join(lines).strip(), stderr_b.decode("utf-8", errors="replace").strip()
    finally:
        if not stderr_task.done():
            stderr_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stderr_task


@dataclass(slots=True)
class RunProgressEvent:
    kind: ProgressKind
    summary: str
    detail: str | None = None
    tool_name: str | None = None
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, str | None]:
        return {
            "kind": self.kind,
            "summary": self.summary,
            "detail": self.detail,
            "tool_name": self.tool_name,
            "timestamp": self.timestamp,
        }


@dataclass(slots=True)
class TurnRequest:
    agent_id: str
    prompt: str
    workspace_path: str
    session_mode: Literal["resume", "new"]
    resume_session_id: str | None = None
    model: str | None = None
    permission_mode: PermissionMode = "accept_edits"
    add_dirs: list[str] = field(default_factory=list)
    bridge_env: dict[str, str] = field(default_factory=dict)
    on_progress: Callable[[RunProgressEvent], None] | None = None


@dataclass(slots=True)
class TurnResult:
    ok: bool
    response_text: str = ""
    session_id: str | None = None
    error: str | None = None
    duration_ms: int = 0
    raw_exit_code: int = 0
    stderr_snippet: str | None = None


class AgentAdapter(Protocol):
    """Contract implemented by each native coding-agent harness adapter."""

    kind: str

    def check_health(self) -> AdapterHealth: ...

    def discover_sessions(self, limit: int = 50) -> list[DiscoveredSession]: ...

    async def run_turn(self, request: TurnRequest) -> TurnResult: ...


class AdapterRegistry:
    """Registry allowing new coding-agent harnesses without redesigning WS Team."""

    def __init__(self) -> None:
        self._adapters: dict[str, AgentAdapter] = {}

    def register(self, adapter: AgentAdapter) -> None:
        self._adapters[adapter.kind] = adapter

    def get(self, kind: str) -> AgentAdapter:
        adapter = self._adapters.get(kind)
        if adapter is None:
            known = ", ".join(sorted(self._adapters)) or "(none)"
            raise KeyError(f"Unknown agent adapter '{kind}'. Registered adapters: {known}.")
        return adapter

    def list_kinds(self) -> list[str]:
        return sorted(self._adapters)

    def health_report(self) -> list[AdapterHealth]:
        return [self._adapters[k].check_health() for k in sorted(self._adapters)]

"""Native Claude Code CLI adapter (claude -p --resume --output-format stream-json --verbose)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ws_team.adapters.base import (
    STREAM_READER_LIMIT,
    RunProgressEvent,
    TurnRequest,
    TurnResult,
    short_path,
    stream_process_output,
)
from ws_team.config import Settings
from ws_team.discovery import discover_claude_sessions, lookup_claude_session
from ws_team.models import AdapterHealth, DiscoveredSession

_PERMISSION_MODE_MAP = {
    "accept_edits": "acceptEdits",
    "auto": "auto",
    "plan": "plan",
    "unrestricted": "bypassPermissions",
}

_CLAUDE_PLAN_ALLOWED_TOOLS = (
    "Read",
    "Grep",
    "Glob",
    "Bash(git status *)",
    "Bash(git diff *)",
    "Bash(git show *)",
    "Bash(git log *)",
    "Bash(git branch *)",
    "Bash(git rev-parse *)",
    "Bash(uv run pytest *)",
    "Bash(uv run ruff *)",
    "Bash(pytest *)",
    "Bash(pnpm test *)",
    "Bash(pnpm run *)",
    "Bash(npm test *)",
    "Bash(npm run *)",
)


def _format_claude_tool_use(name: str, tool_input: object) -> RunProgressEvent:
    inp = tool_input if isinstance(tool_input, dict) else {}
    if name == "Bash":
        desc = str(inp.get("description") or "").strip()
        cmd = " ".join(str(inp.get("command") or "").split()).strip()
        summary = desc or cmd or "Running command"
        detail = cmd[:160] if desc and cmd else None
        return RunProgressEvent(
            kind="tool",
            tool_name="Bash",
            summary=f"Bash: {summary[:110]}",
            detail=detail,
        )
    if name in ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit"):
        path = str(inp.get("file_path") or inp.get("notebook_path") or "").strip()
        label = short_path(path) if path else "file"
        return RunProgressEvent(kind="tool", tool_name=name, summary=f"{name}: {label}")
    if name in ("Grep", "Glob"):
        pattern = str(inp.get("pattern") or "").strip()
        return RunProgressEvent(
            kind="tool",
            tool_name=name,
            summary=f"{name}: {pattern[:90]}" if pattern else name,
        )
    if name.startswith("mcp__ws-team__"):
        short_name = name.removeprefix("mcp__ws-team__")
        return RunProgressEvent(kind="tool", tool_name="Khoro", summary=f"Khoro: {short_name}")
    if name in ("Task", "Agent"):
        desc = str(inp.get("description") or inp.get("prompt") or "").strip()
        return RunProgressEvent(
            kind="tool",
            tool_name=name,
            summary=f"Subagent: {desc[:90]}" if desc else "Running subagent",
        )
    return RunProgressEvent(kind="tool", tool_name=name, summary=f"Tool: {name}")


def parse_claude_stream_line(line: str) -> list[RunProgressEvent]:
    """Extract concise human-readable progress events from one Claude stream-json NDJSON line."""
    stripped = line.strip()
    if not stripped.startswith("{"):
        return []
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []

    evt_type = data.get("type")
    if evt_type == "system" and data.get("subtype") == "init":
        model = str(data.get("model") or "").strip()
        return [
            RunProgressEvent(
                kind="init",
                summary=f"Connected to Claude Code{f' ({model})' if model else ''}",
            )
        ]

    if evt_type == "assistant":
        msg = data.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            return []
        events: list[RunProgressEvent] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "tool_use":
                events.append(
                    _format_claude_tool_use(str(block.get("name") or "tool"), block.get("input"))
                )
            elif btype == "thinking":
                events.append(RunProgressEvent(kind="thinking", summary="Reasoning…"))
            elif btype == "text":
                text = " ".join(str(block.get("text") or "").split()).strip()
                if text:
                    events.append(RunProgressEvent(kind="text", summary=text[:140]))
        return events

    if evt_type == "user":
        msg = data.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if isinstance(content, list):
            for block in content:
                if (
                    isinstance(block, dict)
                    and block.get("type") == "tool_result"
                    and block.get("is_error")
                ):
                    raw_err = block.get("content")
                    err_text = (
                        " ".join(str(raw_err).split()).strip()[:120]
                        if isinstance(raw_err, str)
                        else "Tool returned an error"
                    )
                    return [RunProgressEvent(kind="error", summary=err_text)]
        return []

    return []


class ClaudeCodeAdapter:
    """Invokes the native `claude` CLI preserving auth, skills, rules, hooks, and sessions."""

    kind = "claude_code"

    def __init__(self, settings: Settings, binary: str = "claude") -> None:
        self.settings = settings
        self.binary = binary

    def _resolve_binary(self) -> str | None:
        found = shutil.which(self.binary)
        if found:
            return found
        fallback = Path.home() / ".local" / "bin" / "claude"
        return str(fallback) if fallback.exists() else None

    def check_health(self) -> AdapterHealth:
        binary = self._resolve_binary()
        base_meta = {
            "adapter_kind": self.kind,
            "display_name": "Claude Code",
            "default_agent_id": "claude",
            "binary_name": "claude",
            "category": "native",
            "supports_resume": True,
            "supports_streaming": True,
            "supports_mcp": True,
            "default_permission_mode": "auto",
            "install_hint": "npm i -g @anthropic-ai/claude-code",
        }
        if not binary:
            return AdapterHealth(
                **base_meta,
                available=False,
                detail="Native `claude` binary not found in PATH or ~/.local/bin.",
            )
        try:
            proc = subprocess.run(
                [binary, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            version = (
                (proc.stdout or proc.stderr).strip().splitlines()[0]
                if (proc.stdout or proc.stderr)
                else ""
            )
            return AdapterHealth(
                **base_meta,
                available=proc.returncode == 0,
                binary_path=binary,
                version=(version or None) if proc.returncode == 0 else None,
                detail="Native Claude Code CLI ready."
                if proc.returncode == 0
                else (proc.stderr or proc.stdout).strip(),
            )
        except OSError as exc:
            return AdapterHealth(
                **base_meta,
                available=False,
                binary_path=binary,
                detail=str(exc),
            )

    def discover_sessions(self, limit: int = 50) -> list[DiscoveredSession]:
        return discover_claude_sessions(
            self.settings.claude_projects_dir,
            limit=limit,
            protected_patterns=self.settings.protected_workspace_patterns,
        )

    def lookup_session(self, session_id: str) -> DiscoveredSession | None:
        return lookup_claude_session(
            self.settings.claude_projects_dir,
            session_id,
            protected_patterns=self.settings.protected_workspace_patterns,
        )

    def build_command(self, request: TurnRequest, mcp_config_path: str | None) -> list[str]:
        binary = self._resolve_binary() or self.binary
        cmd = [binary, "-p", request.prompt, "--output-format", "stream-json", "--verbose"]

        if request.session_mode == "resume":
            if not request.resume_session_id:
                raise ValueError("Cannot resume Claude Code without a bound session_id.")
            cmd.extend(["--resume", request.resume_session_id])

        if request.model:
            cmd.extend(["--model", request.model])

        mapped_perm = _PERMISSION_MODE_MAP.get(request.permission_mode)
        if mapped_perm:
            cmd.extend(["--permission-mode", mapped_perm])

        for extra_dir in request.add_dirs:
            cmd.extend(["--add-dir", extra_dir])

        allowed_tools: list[str] = []
        if mcp_config_path:
            cmd.extend(["--mcp-config", mcp_config_path])
            allowed_tools.append("mcp__ws-team__*")
        if request.permission_mode == "plan":
            allowed_tools.extend(_CLAUDE_PLAN_ALLOWED_TOOLS)
        if allowed_tools:
            cmd.extend(["--allowedTools", *allowed_tools])

        return cmd

    def _build_env(self, bridge_env: dict[str, str]) -> dict[str, str]:
        env = dict(os.environ)
        # Avoid nested-session guard collisions while preserving user auth and PATH.
        for key in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
            env.pop(key, None)
        env.update(bridge_env)
        return env

    async def run_turn(self, request: TurnRequest) -> TurnResult:
        started = time.monotonic()
        binary = self._resolve_binary()
        if not binary:
            return TurnResult(
                ok=False,
                error="Native `claude` binary was not found. Install or verify Claude Code on PATH.",
            )

        if request.session_mode == "resume" and not request.resume_session_id:
            return TurnResult(
                ok=False,
                error="Strict session continuity: resume requested but no bound session_id is set.",
            )

        mcp_path: str | None = None
        try:
            mcp_payload = {
                "mcpServers": {
                    "ws-team": {
                        "command": sys.executable,
                        "args": ["-m", "ws_team.mcp_server"],
                        "env": request.bridge_env,
                    }
                }
            }
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".json", prefix="ws-team-claude-mcp-", delete=False
            ) as tmp:
                json.dump(mcp_payload, tmp)
                mcp_path = tmp.name

            cmd = self.build_command(request, mcp_path)
            cwd = (
                request.workspace_path
                if Path(request.workspace_path).is_dir()
                else str(self.settings.default_workspace)
            )

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=cwd,
                env=self._build_env(request.bridge_env),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=STREAM_READER_LIMIT,
            )
            try:
                stdout_text, stderr_text = await stream_process_output(
                    proc,
                    line_parser=parse_claude_stream_line,
                    on_progress=request.on_progress,
                )
            except asyncio.CancelledError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
                raise

            duration_ms = int((time.monotonic() - started) * 1000)
            return self.parse_output(
                request=request,
                exit_code=proc.returncode or 0,
                stdout_text=stdout_text,
                stderr_text=stderr_text,
                duration_ms=duration_ms,
            )
        finally:
            if mcp_path:
                with contextlib.suppress(OSError):
                    Path(mcp_path).unlink(missing_ok=True)

    @staticmethod
    def parse_output(
        *,
        request: TurnRequest,
        exit_code: int,
        stdout_text: str,
        stderr_text: str,
        duration_ms: int,
    ) -> TurnResult:
        payload = _extract_json_object(stdout_text)

        if exit_code != 0:
            err_detail = (
                (payload.get("result") if isinstance(payload, dict) else None)
                or stdout_text
                or stderr_text
                or f"claude exited with code {exit_code}"
            )
            prefix = (
                f"Failed to resume Claude Code session '{request.resume_session_id}' "
                "(no new session was substituted): "
                if request.session_mode == "resume"
                else "Claude Code execution failed: "
            )
            return TurnResult(
                ok=False,
                error=f"{prefix}{err_detail[:600]}",
                duration_ms=duration_ms,
                raw_exit_code=exit_code,
                stderr_snippet=stderr_text[:400] or None,
            )

        if not isinstance(payload, dict):
            return TurnResult(
                ok=False,
                error=f"Unexpected non-JSON output from Claude Code: {stdout_text[:300]}",
                duration_ms=duration_ms,
                raw_exit_code=exit_code,
                stderr_snippet=stderr_text[:400] or None,
            )

        returned_sid = payload.get("session_id")
        is_error = bool(payload.get("is_error"))
        result_text = str(payload.get("result") or "").strip()
        raw_denials = payload.get("permission_denials")
        denial_note = ""
        if isinstance(raw_denials, list) and raw_denials:
            denial_note = (
                f" ({len(raw_denials)} tool permission prompt(s) denied in headless mode — "
                "set Permission mode to 'auto' in Session settings to allow safe git/test commands.)"
            )

        if is_error:
            return TurnResult(
                ok=False,
                session_id=returned_sid if isinstance(returned_sid, str) else None,
                error=(result_text or "Claude Code reported an execution error.") + denial_note,
                duration_ms=duration_ms,
                raw_exit_code=exit_code,
                stderr_snippet=stderr_text[:400] or None,
            )

        if (
            request.session_mode == "resume"
            and isinstance(returned_sid, str)
            and request.resume_session_id
            and returned_sid != request.resume_session_id
        ):
            return TurnResult(
                ok=False,
                session_id=returned_sid,
                error=(
                    f"Session continuity mismatch: requested Claude session "
                    f"'{request.resume_session_id}' but CLI returned '{returned_sid}'."
                ),
                duration_ms=duration_ms,
                raw_exit_code=exit_code,
            )

        return TurnResult(
            ok=True,
            response_text=result_text,
            session_id=returned_sid if isinstance(returned_sid, str) else request.resume_session_id,
            duration_ms=duration_ms,
            raw_exit_code=exit_code,
            stderr_snippet=stderr_text[:400] or None,
        )


def _extract_json_object(text: str) -> dict | None:
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    last_dict: dict | None = None
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
            if not isinstance(parsed, dict):
                continue
            if parsed.get("type") == "result":
                return parsed
            if last_dict is None:
                last_dict = parsed
        except json.JSONDecodeError:
            continue
    return last_dict

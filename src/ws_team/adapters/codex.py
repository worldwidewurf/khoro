"""Native OpenAI Codex CLI adapter (codex exec --json / codex exec resume --json)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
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
from ws_team.discovery import discover_codex_sessions, lookup_codex_session
from ws_team.models import AdapterHealth, DiscoveredSession


def parse_codex_stream_line(line: str) -> list[RunProgressEvent]:
    """Extract live progress events from one `codex exec --json` JSONL line."""
    stripped = line.strip()
    if not stripped.startswith("{"):
        return []
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []

    evt_type = str(data.get("type") or "")
    if evt_type == "thread.started":
        tid = str(data.get("thread_id") or "")
        return [
            RunProgressEvent(
                kind="init",
                summary=f"Connected to Codex{f' ({tid[:8]})' if tid else ''}",
            )
        ]

    if evt_type in ("item.started", "item.completed"):
        item = data.get("item")
        if not isinstance(item, dict):
            return []
        itype = str(item.get("type") or "")
        if itype == "command_execution" and evt_type == "item.started":
            cmd = " ".join(str(item.get("command") or "").split()).strip()
            return [
                RunProgressEvent(
                    kind="tool",
                    tool_name="Shell",
                    summary=f"Shell: {cmd[:110]}" if cmd else "Running command",
                )
            ]
        if itype == "file_change" and evt_type == "item.completed":
            changes = item.get("changes")
            if isinstance(changes, list) and changes:
                first = changes[0]
                path = str(first.get("path") or "") if isinstance(first, dict) else ""
                label = short_path(path) if path else f"{len(changes)} file(s)"
                return [RunProgressEvent(kind="tool", tool_name="Edit", summary=f"Edit: {label}")]
        if itype == "mcp_tool_call" and evt_type == "item.started":
            tool = str(item.get("tool") or item.get("name") or "mcp")
            return [RunProgressEvent(kind="tool", tool_name="MCP", summary=f"MCP: {tool}")]
        if itype == "reasoning" and evt_type == "item.completed":
            return [RunProgressEvent(kind="thinking", summary="Reasoning…")]
        if itype == "agent_message" and evt_type == "item.completed":
            text = " ".join(str(item.get("text") or "").split()).strip()
            if text:
                return [RunProgressEvent(kind="text", summary=text[:140])]

    if evt_type in ("error", "turn.failed"):
        err = data.get("message") or (
            data.get("error", {}).get("message") if isinstance(data.get("error"), dict) else ""
        )
        msg = " ".join(str(err or "Codex error").split()).strip()
        return [RunProgressEvent(kind="error", summary=msg[:130])]

    return []


class CodexAdapter:
    """Invokes the native `codex` CLI preserving ChatGPT/API auth, skills, rules, and sessions."""

    kind = "codex"

    def __init__(self, settings: Settings, binary: str = "codex") -> None:
        self.settings = settings
        self.binary = binary

    def _resolve_binary(self) -> str | None:
        found = shutil.which(self.binary)
        if found:
            return found
        fallback = Path.home() / ".local" / "bin" / "codex"
        return str(fallback) if fallback.exists() else None

    def check_health(self) -> AdapterHealth:
        binary = self._resolve_binary()
        base_meta = {
            "adapter_kind": self.kind,
            "display_name": "OpenAI Codex CLI",
            "default_agent_id": "codex",
            "binary_name": "codex",
            "category": "native",
            "supports_resume": True,
            "supports_streaming": True,
            "supports_mcp": True,
            "default_permission_mode": "auto",
            "install_hint": "npm i -g @openai/codex",
        }
        if not binary:
            return AdapterHealth(
                **base_meta,
                available=False,
                detail="Native `codex` binary not found on PATH.",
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
                detail="Native Codex CLI ready."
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
        return discover_codex_sessions(
            self.settings.codex_home_dir,
            limit=limit,
            protected_patterns=self.settings.protected_workspace_patterns,
        )

    def lookup_session(self, session_id: str) -> DiscoveredSession | None:
        return lookup_codex_session(
            self.settings.codex_home_dir,
            session_id,
            protected_patterns=self.settings.protected_workspace_patterns,
        )

    def build_command(self, request: TurnRequest) -> list[str]:
        binary = self._resolve_binary() or self.binary
        mcp_overrides = [
            "-c",
            f"mcp_servers.khoro.command={json.dumps(sys.executable)}",
            "-c",
            'mcp_servers.khoro.args=["-m","ws_team.mcp_server"]',
        ]

        if request.session_mode == "resume":
            if not request.resume_session_id:
                raise ValueError("Cannot resume Codex without a bound session_id.")
            cmd = [binary, "exec", "resume", "--json", "--skip-git-repo-check", *mcp_overrides]
            if request.model:
                cmd.extend(["--model", request.model])
            if request.permission_mode == "unrestricted":
                cmd.append("--dangerously-bypass-approvals-and-sandbox")
            elif request.permission_mode in ("auto", "accept_edits"):
                cmd.append("--full-auto")
            cmd.extend([request.resume_session_id, request.prompt])
            return cmd

        cmd = [binary, "exec", "--json", "--skip-git-repo-check", *mcp_overrides]
        if request.model:
            cmd.extend(["--model", request.model])
        if request.permission_mode == "unrestricted":
            cmd.append("--dangerously-bypass-approvals-and-sandbox")
        elif request.permission_mode == "plan":
            cmd.extend(["--sandbox", "read-only"])
        elif request.permission_mode in ("auto", "accept_edits"):
            cmd.append("--full-auto")
        for extra_dir in request.add_dirs:
            cmd.extend(["--add-dir", extra_dir])
        cmd.append(request.prompt)
        return cmd

    async def run_turn(self, request: TurnRequest) -> TurnResult:
        started = time.monotonic()
        binary = self._resolve_binary()
        if not binary:
            return TurnResult(
                ok=False,
                error="Native `codex` binary was not found on PATH.",
            )
        if request.session_mode == "resume" and not request.resume_session_id:
            return TurnResult(
                ok=False,
                error="Strict session continuity: resume requested but no bound session_id is set.",
            )

        cmd = self.build_command(request)
        cwd = (
            request.workspace_path
            if Path(request.workspace_path).is_dir()
            else str(self.settings.default_workspace)
        )
        env = dict(os.environ)
        env.update(request.bridge_env)

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=STREAM_READER_LIMIT,
        )
        try:
            stdout_text, stderr_text = await stream_process_output(
                proc,
                line_parser=parse_codex_stream_line,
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

    @staticmethod
    def parse_output(
        *,
        request: TurnRequest,
        exit_code: int,
        stdout_text: str,
        stderr_text: str,
        duration_ms: int,
    ) -> TurnResult:
        thread_id: str | None = None
        last_message = ""
        last_error: str | None = None

        for raw_line in stdout_text.splitlines():
            line = raw_line.strip()
            if not line.startswith("{"):
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            evt_type = data.get("type")
            if evt_type == "thread.started" and isinstance(data.get("thread_id"), str):
                thread_id = data["thread_id"]
            elif evt_type == "item.completed" and isinstance(data.get("item"), dict):
                item = data["item"]
                if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                    last_message = item["text"].strip()
            elif evt_type in ("error", "turn.failed"):
                err = data.get("message") or (
                    data.get("error", {}).get("message")
                    if isinstance(data.get("error"), dict)
                    else None
                )
                if isinstance(err, str) and err.strip():
                    last_error = err.strip()

        if exit_code != 0 or last_error:
            detail = last_error or stderr_text or stdout_text or f"codex exited with {exit_code}"
            prefix = (
                f"Failed to resume Codex session '{request.resume_session_id}' "
                "(no new session was substituted): "
                if request.session_mode == "resume"
                else "Codex CLI execution failed: "
            )
            return TurnResult(
                ok=False,
                session_id=thread_id,
                error=f"{prefix}{detail[:600]}",
                duration_ms=duration_ms,
                raw_exit_code=exit_code,
                stderr_snippet=stderr_text[:400] or None,
            )

        if (
            request.session_mode == "resume"
            and thread_id
            and request.resume_session_id
            and thread_id != request.resume_session_id
        ):
            return TurnResult(
                ok=False,
                session_id=thread_id,
                error=(
                    f"Session continuity mismatch: requested Codex session "
                    f"'{request.resume_session_id}' but CLI returned '{thread_id}'."
                ),
                duration_ms=duration_ms,
                raw_exit_code=exit_code,
            )

        return TurnResult(
            ok=True,
            response_text=last_message,
            session_id=thread_id or request.resume_session_id,
            duration_ms=duration_ms,
            raw_exit_code=exit_code,
            stderr_snippet=stderr_text[:400] or None,
        )

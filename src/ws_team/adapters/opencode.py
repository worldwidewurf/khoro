"""Native OpenCode CLI adapter (opencode run --format json --session)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from ws_team.adapters.base import (
    STREAM_READER_LIMIT,
    RunProgressEvent,
    TurnRequest,
    TurnResult,
    stream_process_output,
)
from ws_team.config import Settings
from ws_team.models import AdapterHealth, DiscoveredSession


def parse_opencode_stream_line(line: str) -> list[RunProgressEvent]:
    """Extract live progress events from one `opencode run --format json` NDJSON line."""
    stripped = line.strip()
    if not stripped.startswith("{"):
        return []
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []

    evt = str(data.get("type") or "")
    part = data.get("part") if isinstance(data.get("part"), dict) else {}
    if evt == "step_start":
        return [RunProgressEvent(kind="thinking", summary="Reasoning…")]
    if evt == "tool_use":
        tool = str(part.get("tool") or data.get("tool") or "tool")
        return [RunProgressEvent(kind="tool", tool_name=tool, summary=f"Tool: {tool}")]
    if evt == "text":
        text = " ".join(str(part.get("text") or data.get("text") or "").split()).strip()
        if text:
            return [RunProgressEvent(kind="text", summary=text[:140])]
    if evt == "error":
        err = data.get("error")
        msg = (
            str(err.get("message") or err)
            if isinstance(err, dict)
            else str(err or "OpenCode error")
        )
        return [RunProgressEvent(kind="error", summary=" ".join(msg.split())[:130])]
    return []


class OpenCodeAdapter:
    """Invokes the open-source `opencode` CLI in JSON streaming mode."""

    kind = "opencode"

    def __init__(self, settings: Settings, binary: str = "opencode") -> None:
        self.settings = settings
        self.binary = binary

    def _resolve_binary(self) -> str | None:
        found = shutil.which(self.binary)
        if found:
            return found
        fallback = Path.home() / ".opencode" / "bin" / "opencode"
        return str(fallback) if fallback.exists() else None

    def check_health(self) -> AdapterHealth:
        binary = self._resolve_binary()
        base_meta = {
            "adapter_kind": self.kind,
            "display_name": "OpenCode",
            "default_agent_id": "opencode",
            "binary_name": "opencode",
            "category": "native",
            "supports_resume": True,
            "supports_streaming": True,
            "supports_mcp": True,
            "default_permission_mode": "auto",
            "install_hint": "curl -fsSL https://opencode.ai/install | bash",
        }
        if not binary:
            return AdapterHealth(
                **base_meta,
                available=False,
                detail="Native `opencode` binary not found in PATH or ~/.opencode/bin.",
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
                detail="Native OpenCode CLI ready."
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
        return []

    def build_command(self, request: TurnRequest) -> list[str]:
        binary = self._resolve_binary() or self.binary
        cmd = [binary, "run", "--format", "json"]
        if request.session_mode == "resume":
            if not request.resume_session_id:
                raise ValueError("Cannot resume OpenCode without a bound session_id.")
            cmd.extend(["--session", request.resume_session_id])
        if request.model:
            cmd.extend(["-m", request.model])
        if request.permission_mode in ("auto", "unrestricted"):
            cmd.append("--auto")
        if request.workspace_path and Path(request.workspace_path).is_dir():
            cmd.extend(["--dir", request.workspace_path])
        cmd.append(request.prompt)
        return cmd

    async def run_turn(self, request: TurnRequest) -> TurnResult:
        started = time.monotonic()
        binary = self._resolve_binary()
        if not binary:
            return TurnResult(ok=False, error="Native `opencode` binary was not found.")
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
                line_parser=parse_opencode_stream_line,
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
        session_id: str | None = None
        chunks: list[str] = []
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
            sid = data.get("sessionID") or data.get("session_id")
            if isinstance(sid, str) and sid:
                session_id = sid
            evt = data.get("type")
            part = data.get("part") if isinstance(data.get("part"), dict) else {}
            if evt == "text":
                text = part.get("text") or data.get("text")
                if isinstance(text, str) and text:
                    chunks.append(text)
            elif evt == "error":
                err = data.get("error")
                last_error = (
                    str(err.get("message") or err)
                    if isinstance(err, dict)
                    else str(err or "OpenCode error")
                )

        if exit_code != 0 or last_error:
            detail = last_error or stderr_text or stdout_text or f"opencode exited with {exit_code}"
            prefix = (
                f"Failed to resume OpenCode session '{request.resume_session_id}' "
                "(no new session was substituted): "
                if request.session_mode == "resume"
                else "OpenCode execution failed: "
            )
            return TurnResult(
                ok=False,
                session_id=session_id,
                error=f"{prefix}{detail[:600]}",
                duration_ms=duration_ms,
                raw_exit_code=exit_code,
                stderr_snippet=stderr_text[:400] or None,
            )

        if (
            request.session_mode == "resume"
            and session_id
            and request.resume_session_id
            and session_id != request.resume_session_id
        ):
            return TurnResult(
                ok=False,
                session_id=session_id,
                error=(
                    f"Session continuity mismatch: requested OpenCode session "
                    f"'{request.resume_session_id}' but CLI returned '{session_id}'."
                ),
                duration_ms=duration_ms,
                raw_exit_code=exit_code,
            )

        return TurnResult(
            ok=True,
            response_text="".join(chunks).strip(),
            session_id=session_id or request.resume_session_id,
            duration_ms=duration_ms,
            raw_exit_code=exit_code,
            stderr_snippet=stderr_text[:400] or None,
        )

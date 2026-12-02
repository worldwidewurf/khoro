"""Native Gemini CLI adapter (gemini -p --output-format stream-json --resume)."""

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

_GEMINI_APPROVAL_MAP = {
    "accept_edits": "auto_edit",
    "auto": "auto_edit",
    "plan": "plan",
    "unrestricted": "yolo",
}


def parse_gemini_stream_line(line: str) -> list[RunProgressEvent]:
    """Extract live progress events from one `gemini -o stream-json` NDJSON line."""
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
    if evt == "init":
        model = str(data.get("model") or "").strip()
        return [
            RunProgressEvent(
                kind="init",
                summary=f"Connected to Gemini CLI{f' ({model})' if model else ''}",
            )
        ]
    if evt == "tool_use":
        name = str(data.get("tool_name") or data.get("name") or "tool")
        return [RunProgressEvent(kind="tool", tool_name=name, summary=f"Tool: {name}")]
    if evt == "tool_result" and data.get("status") == "error":
        msg = " ".join(str(data.get("output") or "Tool error").split()).strip()
        return [RunProgressEvent(kind="error", summary=msg[:120])]
    if evt == "message" and data.get("role") == "assistant":
        text = " ".join(str(data.get("content") or "").split()).strip()
        if text:
            return [RunProgressEvent(kind="text", summary=text[:140])]
    if evt == "error":
        msg = " ".join(str(data.get("message") or "Gemini CLI error").split()).strip()
        return [RunProgressEvent(kind="error", summary=msg[:120])]
    return []


class GeminiCliAdapter:
    """Invokes Google's open-source `gemini` CLI in headless stream-json mode."""

    kind = "gemini_cli"

    def __init__(self, settings: Settings, binary: str = "gemini") -> None:
        self.settings = settings
        self.binary = binary

    def _resolve_binary(self) -> str | None:
        return shutil.which(self.binary)

    def check_health(self) -> AdapterHealth:
        binary = self._resolve_binary()
        base_meta = {
            "adapter_kind": self.kind,
            "display_name": "Gemini CLI",
            "default_agent_id": "gemini",
            "binary_name": "gemini",
            "category": "native",
            "supports_resume": True,
            "supports_streaming": True,
            "supports_mcp": True,
            "default_permission_mode": "accept_edits",
            "install_hint": "npm i -g @google/gemini-cli",
        }
        if not binary:
            return AdapterHealth(
                **base_meta,
                available=False,
                detail="Native `gemini` binary not found on PATH.",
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
                detail="Native Gemini CLI ready."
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
        cmd = [binary, "-p", request.prompt, "-o", "stream-json", "--skip-trust"]
        if request.session_mode == "resume":
            if not request.resume_session_id:
                raise ValueError("Cannot resume Gemini CLI without a bound session_id.")
            cmd.extend(["--resume", request.resume_session_id])
        if request.model:
            cmd.extend(["-m", request.model])
        approval = _GEMINI_APPROVAL_MAP.get(request.permission_mode)
        if approval:
            cmd.extend(["--approval-mode", approval])
        for extra_dir in request.add_dirs:
            cmd.extend(["--include-directories", extra_dir])
        return cmd

    async def run_turn(self, request: TurnRequest) -> TurnResult:
        started = time.monotonic()
        binary = self._resolve_binary()
        if not binary:
            return TurnResult(ok=False, error="Native `gemini` binary was not found on PATH.")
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
                line_parser=parse_gemini_stream_line,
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
        result_error: str | None = None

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
            evt = data.get("type")
            if isinstance(data.get("session_id"), str) and data["session_id"]:
                session_id = data["session_id"]
            if evt == "message" and data.get("role") == "assistant":
                content = data.get("content")
                if isinstance(content, str) and content:
                    chunks.append(content)
            elif evt == "result" and data.get("status") == "error":
                result_error = str(data.get("error") or "Gemini CLI reported an error.")
            elif evt == "error":
                result_error = str(data.get("message") or "Gemini CLI reported an error.")

        if exit_code != 0 or result_error:
            detail = result_error or stderr_text or stdout_text or f"gemini exited with {exit_code}"
            prefix = (
                f"Failed to resume Gemini CLI session '{request.resume_session_id}' "
                "(no new session was substituted): "
                if request.session_mode == "resume"
                else "Gemini CLI execution failed: "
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
                    f"Session continuity mismatch: requested Gemini session "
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

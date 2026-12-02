"""Data-driven CLI harness presets (Hermes, Muse, Kiro, Droid, Qwen, Goose, Vibe, Cursor, Copilot, Amp, Aider)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from ws_team.adapters.base import (
    STREAM_READER_LIMIT,
    RunProgressEvent,
    TurnRequest,
    TurnResult,
    stream_process_output,
)
from ws_team.config import Settings
from ws_team.discovery import discover_hermes_sessions
from ws_team.models import AdapterHealth, DiscoveredSession, PermissionMode


@dataclass(frozen=True, slots=True)
class CliPresetSpec:
    kind: str
    display_name: str
    default_agent_id: str
    binary_name: str
    base_args: tuple[str, ...]
    prompt_flag: str | None  # e.g. "-q", "-p", "--message", or None (positional)
    resume_flag: str | None  # e.g. "--resume", "--resume-id", "--session-id", or None
    model_flag: str | None = "--model"
    stream_json: bool = False
    supports_mcp: bool = True
    default_permission_mode: PermissionMode = "accept_edits"
    install_hint: str = ""
    fallback_paths: tuple[str, ...] = ()


BUILTIN_CLI_PRESETS: tuple[CliPresetSpec, ...] = (
    CliPresetSpec(
        kind="hermes",
        display_name="Hermes Agent",
        default_agent_id="hermes",
        binary_name="hermes",
        base_args=("chat",),
        prompt_flag="-q",
        resume_flag="--resume",
        model_flag="--model",
        stream_json=False,
        supports_mcp=True,
        install_hint="https://github.com/NousResearch/hermes-agent",
    ),
    CliPresetSpec(
        kind="muse",
        display_name="Muse Code",
        default_agent_id="muse",
        binary_name="muse",
        base_args=(
            "exec",
            "--json",
            "--trust-workspace",
            "--approval-mode",
            "never",
            "--user-input-auto-resolve",
        ),
        prompt_flag=None,
        resume_flag="--session-id",
        model_flag="--model",
        stream_json=True,
        supports_mcp=True,
        install_hint="curl -fsSL https://dev.meta.ai/install.sh | bash",
    ),
    CliPresetSpec(
        kind="kiro",
        display_name="Kiro CLI",
        default_agent_id="kiro",
        binary_name="kiro-cli",
        base_args=("chat", "--output-format", "stream-json"),
        prompt_flag=None,
        resume_flag="--resume-id",
        model_flag="--model",
        stream_json=True,
        supports_mcp=True,
        install_hint="https://kiro.dev/cli",
    ),
    CliPresetSpec(
        kind="droid",
        display_name="Factory Droid",
        default_agent_id="droid",
        binary_name="droid",
        base_args=("exec", "--output-format", "stream-json"),
        prompt_flag=None,
        resume_flag="--session-id",
        model_flag="--model",
        stream_json=True,
        supports_mcp=True,
        install_hint="https://docs.factory.ai",
    ),
    CliPresetSpec(
        kind="qwen_code",
        display_name="Qwen Code",
        default_agent_id="qwen",
        binary_name="qwen",
        base_args=("--output-format", "stream-json"),
        prompt_flag="-p",
        resume_flag="--resume",
        model_flag="--model",
        stream_json=True,
        supports_mcp=True,
        install_hint="npm i -g @qwen-code/qwen-code",
    ),
    CliPresetSpec(
        kind="goose",
        display_name="Goose",
        default_agent_id="goose",
        binary_name="goose",
        base_args=("run",),
        prompt_flag="-t",
        resume_flag="--name",
        model_flag=None,
        stream_json=False,
        supports_mcp=True,
        install_hint="https://block.github.io/goose",
    ),
    CliPresetSpec(
        kind="vibe",
        display_name="Mistral Vibe",
        default_agent_id="vibe",
        binary_name="vibe",
        base_args=(),
        prompt_flag="-p",
        resume_flag="--resume",
        model_flag=None,
        stream_json=False,
        supports_mcp=True,
        install_hint="https://docs.mistral.ai",
    ),
    CliPresetSpec(
        kind="cursor",
        display_name="Cursor Agent CLI",
        default_agent_id="cursor",
        binary_name="agent",
        base_args=("--output-format", "stream-json"),
        prompt_flag="-p",
        resume_flag="--resume",
        model_flag="--model",
        stream_json=True,
        supports_mcp=True,
        install_hint="curl https://cursor.com/install -fsS | bash",
    ),
    CliPresetSpec(
        kind="copilot",
        display_name="GitHub Copilot CLI",
        default_agent_id="copilot",
        binary_name="copilot",
        base_args=(),
        prompt_flag="-p",
        resume_flag=None,
        model_flag="--model",
        stream_json=False,
        supports_mcp=True,
        install_hint="npm i -g @github/copilot",
    ),
    CliPresetSpec(
        kind="amp",
        display_name="Amp",
        default_agent_id="amp",
        binary_name="amp",
        base_args=(),
        prompt_flag="-x",
        resume_flag=None,
        model_flag=None,
        stream_json=False,
        supports_mcp=True,
        install_hint="npm i -g @sourcegraph/amp",
    ),
    CliPresetSpec(
        kind="aider",
        display_name="Aider",
        default_agent_id="aider",
        binary_name="aider",
        base_args=("--yes-always", "--no-pretty"),
        prompt_flag="--message",
        resume_flag=None,
        model_flag="--model",
        stream_json=False,
        supports_mcp=False,
        install_hint="uv tool install aider-chat",
    ),
)


def parse_generic_stream_line(line: str) -> list[RunProgressEvent]:
    """Best-effort live progress parser for JSON-streaming or text CLI presets."""
    stripped = line.strip()
    if not stripped:
        return []
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            payload_type = str(data.get("payload_type") or "")
            payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
            if payload_type == "run.terminal.completed":
                text = str(payload.get("text") or "").strip()
                if text:
                    return [RunProgressEvent(kind="text", summary=" ".join(text.split())[:140])]
                return []
            if (
                payload_type.startswith("run.terminal.")
                and payload_type != "run.terminal.completed"
            ):
                reason = str(payload.get("reason") or payload_type)
                return [RunProgressEvent(kind="error", summary=" ".join(reason.split())[:130])]
            if payload_type == "task.lifecycle.started":
                evt = payload.get("event") if isinstance(payload.get("event"), dict) else {}
                task_kind = str(evt.get("task_kind") or "")
                if task_kind:
                    return [
                        RunProgressEvent(
                            kind="tool", tool_name=task_kind, summary=f"Running: {task_kind}"
                        )
                    ]
                return []

            tool = data.get("tool_name") or data.get("tool") or data.get("name")
            evt_type = str(data.get("type") or data.get("event") or "")
            if tool and ("tool" in evt_type or evt_type == "tool_use"):
                return [RunProgressEvent(kind="tool", tool_name=str(tool), summary=f"Tool: {tool}")]
            if evt_type in ("error", "turn.failed"):
                msg = str(data.get("error") or data.get("message") or "CLI error")
                return [RunProgressEvent(kind="error", summary=" ".join(msg.split())[:130])]
            text = data.get("result") or data.get("response") or data.get("text")
            if isinstance(text, str) and text.strip():
                return [RunProgressEvent(kind="text", summary=" ".join(text.split())[:140])]
            return []
    return [RunProgressEvent(kind="text", summary=stripped[:140])]


class PresetCliAdapter:
    """Adapter for any preset coding CLI with strict resume checks and live output streaming."""

    def __init__(self, settings: Settings, spec: CliPresetSpec) -> None:
        self.settings = settings
        self.spec = spec
        self.kind = spec.kind

    def _resolve_binary(self) -> str | None:
        found = shutil.which(self.spec.binary_name)
        if found:
            return found
        for rel in (f".local/bin/{self.spec.binary_name}", *self.spec.fallback_paths):
            candidate = Path.home() / rel
            if candidate.exists():
                return str(candidate)
        return None

    def check_health(self) -> AdapterHealth:
        binary = self._resolve_binary()
        base_meta = {
            "adapter_kind": self.spec.kind,
            "display_name": self.spec.display_name,
            "default_agent_id": self.spec.default_agent_id,
            "binary_name": self.spec.binary_name,
            "category": "preset",
            "supports_resume": self.spec.resume_flag is not None,
            "supports_streaming": True,
            "supports_mcp": self.spec.supports_mcp,
            "default_permission_mode": self.spec.default_permission_mode,
            "install_hint": self.spec.install_hint,
        }
        if not binary:
            return AdapterHealth(
                **base_meta,
                available=False,
                detail=f"Native `{self.spec.binary_name}` binary not found on PATH.",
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
                detail=f"{self.spec.display_name} CLI ready."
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
        if self.spec.kind == "hermes":
            return discover_hermes_sessions(
                self.settings.hermes_home_dir,
                limit=limit,
                protected_patterns=self.settings.protected_workspace_patterns,
            )
        return []

    def build_command(self, request: TurnRequest) -> list[str]:
        binary = self._resolve_binary() or self.spec.binary_name
        cmd = [binary, *self.spec.base_args]
        if request.session_mode == "resume" and self.spec.resume_flag:
            if not request.resume_session_id:
                raise ValueError(
                    f"Cannot resume {self.spec.display_name} without a bound session_id."
                )
            cmd.extend([self.spec.resume_flag, request.resume_session_id])
        if request.model and self.spec.model_flag:
            cmd.extend([self.spec.model_flag, request.model])
        if self.spec.prompt_flag:
            cmd.extend([self.spec.prompt_flag, request.prompt])
        else:
            cmd.append(request.prompt)
        return cmd

    async def run_turn(self, request: TurnRequest) -> TurnResult:
        started = time.monotonic()
        binary = self._resolve_binary()
        if not binary:
            return TurnResult(
                ok=False,
                error=(
                    f"{self.spec.display_name} (`{self.spec.binary_name}`) was not found on PATH. "
                    f"Install: {self.spec.install_hint}"
                ),
            )
        if (
            request.session_mode == "resume"
            and self.spec.resume_flag
            and not request.resume_session_id
        ):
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
                line_parser=parse_generic_stream_line,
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

    def parse_output(
        self,
        *,
        request: TurnRequest,
        exit_code: int,
        stdout_text: str,
        stderr_text: str,
        duration_ms: int,
    ) -> TurnResult:
        if exit_code != 0:
            detail = (
                stderr_text or stdout_text or f"{self.spec.binary_name} exited with {exit_code}"
            )
            prefix = (
                f"Failed to resume {self.spec.display_name} session '{request.resume_session_id}' "
                "(no new session was substituted): "
                if request.session_mode == "resume" and self.spec.resume_flag
                else f"{self.spec.display_name} execution failed: "
            )
            return TurnResult(
                ok=False,
                error=f"{prefix}{detail[:600]}",
                duration_ms=duration_ms,
                raw_exit_code=exit_code,
                stderr_snippet=stderr_text[:400] or None,
            )

        session_id: str | None = None
        response_text = stdout_text.strip()
        if self.spec.stream_json:
            text_chunks: list[str] = []
            final_result: str | None = None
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
                sid = data.get("session_id") or data.get("sessionId") or data.get("thread_id")
                if not sid and isinstance(data.get("stream"), dict):
                    stream_obj = data["stream"]
                    if stream_obj.get("kind") == "session" and isinstance(
                        stream_obj.get("id"), str
                    ):
                        sid = stream_obj["id"]
                if isinstance(sid, str) and sid:
                    session_id = sid
                payload = data.get("payload") if isinstance(data.get("payload"), dict) else None
                if (
                    data.get("payload_type") == "run.terminal.completed"
                    and payload is not None
                    and isinstance(payload.get("text"), str)
                    and payload["text"].strip()
                ):
                    final_result = payload["text"].strip()
                elif isinstance(data.get("result"), str) and data["result"].strip():
                    final_result = data["result"].strip()
                elif isinstance(data.get("response"), str) and data["response"].strip():
                    final_result = data["response"].strip()
                elif isinstance(data.get("text"), str) and data["text"].strip():
                    text_chunks.append(data["text"])
            if final_result is not None:
                response_text = final_result
            elif text_chunks:
                response_text = "".join(text_chunks).strip()

        return TurnResult(
            ok=True,
            response_text=response_text,
            session_id=session_id or request.resume_session_id,
            duration_ms=duration_ms,
            raw_exit_code=exit_code,
            stderr_snippet=stderr_text[:400] or None,
        )

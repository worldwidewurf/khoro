"""Native Google Antigravity CLI adapter (agy -p --resume --output-format stream-json)."""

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
    short_path,
    stream_process_output,
)
from ws_team.config import Settings
from ws_team.discovery import discover_antigravity_sessions, lookup_antigravity_session
from ws_team.models import AdapterHealth, DiscoveredSession

_AGY_MODE_MAP = {
    "accept_edits": "accept-edits",
    # Map `auto` to `accept-edits` + dev allow-rules because some accounts lack `--mode auto`
    # and otherwise fall back to interactive `request-review` mode.
    "auto": "accept-edits",
    "plan": "plan",
}

_AGY_READONLY_ALLOW_RULES = [
    "mcp(khoro/*)",
    # Git & shell navigation / text inspection
    "command(git)",
    "command(cd)",
    "command(pwd)",
    "command(ls)",
    "command(tree)",
    "command(find)",
    "command(fd)",
    "command(rg)",
    "command(grep)",
    "command(egrep)",
    "command(fgrep)",
    "command(cat)",
    "command(head)",
    "command(tail)",
    "command(wc)",
    "command(diff)",
    "command(sed)",
    "command(awk)",
    "command(sort)",
    "command(uniq)",
    "command(cut)",
    "command(tr)",
    "command(echo)",
    "command(printf)",
    "command(which)",
    "command(stat)",
    "command(file)",
    "command(jq)",
    "command(yq)",
    "command(env)",
    "command(printenv)",
    "command(xargs)",
    "command(test)",
    "command([)",
    "command(true)",
    "command(false)",
    # Python, JS/TS, Go, Rust read-only checks & test runners
    "command(uv run pytest)",
    "command(uv run ruff)",
    "command(uv run mypy)",
    "command(uv run pyright)",
    "command(pytest)",
    "command(ruff)",
    "command(mypy)",
    "command(pyright)",
    "command(npm test)",
    "command(npm run)",
    "command(pnpm test)",
    "command(pnpm run)",
    "command(pnpm --filter)",
    "command(pnpm exec)",
    "command(yarn test)",
    "command(yarn run)",
    "command(bun test)",
    "command(bun run)",
    "command(npx)",
    "command(vitest)",
    "command(jest)",
    "command(tsc)",
    "command(eslint)",
    "command(prettier)",
    "command(biome)",
    "command(tsx)",
    "command(go test)",
    "command(go vet)",
    "command(cargo test)",
    "command(cargo check)",
    "command(cargo clippy)",
    # Container / DB / GitHub read-only inspection
    "command(docker ps)",
    "command(docker logs)",
    "command(docker inspect)",
    "command(docker compose ps)",
    "command(docker compose logs)",
    "command(gh pr view)",
    "command(gh pr diff)",
    "command(gh pr list)",
    "command(gh pr checks)",
    "command(gh issue view)",
    "command(gh issue list)",
    "command(gh status)",
    "command(ss)",
    "command(lsof)",
]

_AGY_DEV_WRITE_ALLOW_RULES = [
    "command(uv)",
    "command(pip)",
    "command(python3)",
    "command(python)",
    "command(npm)",
    "command(pnpm)",
    "command(yarn)",
    "command(bun)",
    "command(node)",
    "command(go)",
    "command(cargo)",
    "command(rustc)",
    "command(make)",
    "command(just)",
    "command(mkdir)",
    "command(touch)",
    "command(cp)",
    "command(mv)",
    "command(psql)",
    "command(sqlite3)",
    "command(alembic)",
    "command(prisma)",
    "command(drizzle-kit)",
    "command(docker compose)",
    "command(curl http://127.0.0.1)",
    "command(curl http://localhost)",
    "command(curl -s http://127.0.0.1)",
    "command(curl -s http://localhost)",
    "command(curl -i http://127.0.0.1)",
    "command(curl -i http://localhost)",
]

_AGY_ALWAYS_DENY_RULES = [
    "command(git push)",
    "command(git reset)",
    "command(git clean)",
    "command(sudo)",
    "command(rm -rf /)",
]

_AGY_PLAN_DENY_RULES = [
    "command(git add)",
    "command(git commit)",
    "command(git checkout)",
    "command(git switch)",
    "command(git stash)",
    "command(git merge)",
    "command(git rebase)",
    "command(git cherry-pick)",
    "command(git tag)",
    "command(git branch -D)",
    "command(git branch -d)",
    "command(rm)",
]


def _build_agy_settings_json(permission_mode: str) -> str:
    allow = list(_AGY_READONLY_ALLOW_RULES)
    deny = list(_AGY_ALWAYS_DENY_RULES)
    if permission_mode in ("accept_edits", "auto", "unrestricted"):
        allow.extend(_AGY_DEV_WRITE_ALLOW_RULES)
    else:
        deny.extend(_AGY_PLAN_DENY_RULES)
    return json.dumps({"permissions": {"allow": allow, "deny": deny}})


def _format_agy_tool_event(tool_name: str, params: dict) -> RunProgressEvent:
    if tool_name == "run_command":
        cmd = " ".join(str(params.get("CommandLine") or "").split()).strip()
        summary = str(params.get("toolSummary") or "").strip() or cmd or "Running command"
        detail = cmd[:160] if summary != cmd and cmd else None
        return RunProgressEvent(
            kind="tool",
            tool_name="Shell",
            summary=f"Shell: {summary[:110]}",
            detail=detail,
        )
    if tool_name in (
        "read_file",
        "view_file",
        "edit_file",
        "replace_file_content",
        "multi_replace_file_content",
        "write_file",
        "write_to_file",
    ):
        path = str(
            params.get("Path") or params.get("TargetFile") or params.get("AbsolutePath") or ""
        ).strip()
        label = short_path(path) if path else "file"
        return RunProgressEvent(kind="tool", tool_name=tool_name, summary=f"{tool_name}: {label}")
    if tool_name == "call_mcp_tool":
        mcp_tool = str(params.get("ToolName") or params.get("ServerName") or "MCP").strip()
        return RunProgressEvent(kind="tool", tool_name="Khoro", summary=f"Khoro: {mcp_tool}")
    if tool_name in ("grep_search", "find_by_name"):
        query = str(params.get("Query") or params.get("Pattern") or "").strip()
        return RunProgressEvent(
            kind="tool",
            tool_name=tool_name,
            summary=f"{tool_name}: {query[:90]}" if query else tool_name,
        )
    return RunProgressEvent(kind="tool", tool_name=tool_name, summary=f"Tool: {tool_name}")


def parse_antigravity_stream_line(line: str) -> list[RunProgressEvent]:
    """Extract concise human-readable progress events from one agy stream-json NDJSON line."""
    stripped = line.strip()
    if not stripped.startswith("{"):
        return []
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []

    evt = data.get("event")
    if evt == "init":
        init_obj = data.get("init") if isinstance(data.get("init"), dict) else {}
        model = str(init_obj.get("model") or "").strip()
        return [
            RunProgressEvent(
                kind="init",
                summary=f"Connected to Antigravity{f' ({model})' if model else ''}",
            )
        ]

    if evt == "step_update":
        step = data.get("step_update")
        if not isinstance(step, dict):
            return []
        step_type = str(step.get("step_type") or "")
        state = str(step.get("state") or "")
        if step_type == "tool":
            tool_name = str(step.get("tool_name") or "tool")
            tool_info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
            params = (
                tool_info.get("parameters") if isinstance(tool_info.get("parameters"), dict) else {}
            )
            if state == "ACTIVE":
                return [_format_agy_tool_event(tool_name, params)]
            if state == "ERROR":
                err = tool_info.get("error") if isinstance(tool_info.get("error"), dict) else {}
                msg = " ".join(str(err.get("message") or "").split()).strip()
                return [
                    RunProgressEvent(
                        kind="error",
                        tool_name=tool_name,
                        summary=f"{tool_name} error: {msg[:110]}" if msg else f"{tool_name} failed",
                    )
                ]
            return []

        if step_type == "agent_response":
            delta = " ".join(str(step.get("text_delta") or "").split()).strip()
            if delta:
                return [RunProgressEvent(kind="text", summary=delta[:140])]
            return [RunProgressEvent(kind="thinking", summary="Reasoning…")]

    return []


class AntigravityAdapter:
    """Invokes the native `agy` CLI preserving Google auth, skills, rules, hooks, and sessions."""

    kind = "antigravity"

    def __init__(self, settings: Settings, binary: str = "agy") -> None:
        self.settings = settings
        self.binary = binary

    def _resolve_binary(self) -> str | None:
        found = shutil.which(self.binary)
        if found:
            return found
        fallback = Path.home() / ".local" / "bin" / "agy"
        return str(fallback) if fallback.exists() else None

    def check_health(self) -> AdapterHealth:
        binary = self._resolve_binary()
        base_meta = {
            "adapter_kind": self.kind,
            "display_name": "Google Antigravity",
            "default_agent_id": "antigravity",
            "binary_name": "agy",
            "category": "native",
            "supports_resume": True,
            "supports_streaming": True,
            "supports_mcp": True,
            "default_permission_mode": "accept_edits",
            "install_hint": "https://antigravity.google",
        }
        if not binary:
            return AdapterHealth(
                **base_meta,
                available=False,
                detail="Native `agy` binary not found in PATH or ~/.local/bin.",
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
                detail="Native Google Antigravity CLI ready."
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
        return discover_antigravity_sessions(
            self.settings.antigravity_data_dir,
            limit=limit,
            protected_patterns=self.settings.protected_workspace_patterns,
        )

    def lookup_session(self, session_id: str) -> DiscoveredSession | None:
        return lookup_antigravity_session(
            self.settings.antigravity_data_dir,
            session_id,
            protected_patterns=self.settings.protected_workspace_patterns,
        )

    def build_command(self, request: TurnRequest) -> list[str]:
        binary = self._resolve_binary() or self.binary
        cmd = [
            binary,
            "-p",
            request.prompt,
            "--output-format",
            "stream-json",
            "--settings",
            _build_agy_settings_json(request.permission_mode),
        ]

        if request.session_mode == "resume":
            if not request.resume_session_id:
                raise ValueError("Cannot resume Antigravity without a bound conversation_id.")
            cmd.extend(["--resume", request.resume_session_id])

        if request.model:
            cmd.extend(["--model", request.model])

        if request.permission_mode == "unrestricted":
            cmd.append("--dangerously-skip-permissions")
        else:
            mapped_mode = _AGY_MODE_MAP.get(request.permission_mode)
            if mapped_mode:
                cmd.extend(["--mode", mapped_mode])

        for extra_dir in request.add_dirs:
            cmd.extend(["--add-dir", extra_dir])

        return cmd

    def _build_env(self, bridge_env: dict[str, str]) -> dict[str, str]:
        env = dict(os.environ)
        # Ensure spawned Antigravity runs cleanly against its own session, not a parent shell turn.
        for key in (
            "ANTIGRAVITY_CONVERSATION_ID",
            "ANTIGRAVITY_LS_ADDRESS",
            "ANTIGRAVITY_CSRF_TOKEN",
            "ANTIGRAVITY_PROJECT_ID",
        ):
            env.pop(key, None)
        env.update(bridge_env)
        return env

    async def run_turn(self, request: TurnRequest) -> TurnResult:
        started = time.monotonic()
        binary = self._resolve_binary()
        if not binary:
            return TurnResult(
                ok=False,
                error="Native `agy` binary was not found. Install or verify Google Antigravity CLI.",
            )

        if request.session_mode == "resume" and not request.resume_session_id:
            return TurnResult(
                ok=False,
                error="Strict session continuity: resume requested but no bound conversation_id is set.",
            )

        cmd = self.build_command(request)
        cwd = (
            request.workspace_path
            if Path(request.workspace_path).is_dir()
            else str(self.settings.default_workspace)
        )

        # Write ephemeral 0600 turn context so a daemon-hosted Antigravity MCP process
        # can authenticate this exact active turn, and remove it immediately on exit.
        runtime_file = self.settings.db_path.parent / "runtime" / "antigravity.json"
        runtime_file.parent.mkdir(parents=True, exist_ok=True)
        runtime_payload = {
            "url": request.bridge_env.get("WS_TEAM_URL", ""),
            "token": request.bridge_env.get("WS_TEAM_TOKEN", ""),
            "agent_id": request.agent_id,
        }
        fd = os.open(str(runtime_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(runtime_payload, handle)

        try:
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
                    line_parser=parse_antigravity_stream_line,
                    on_progress=request.on_progress,
                )
            except asyncio.CancelledError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
                raise
        finally:
            with contextlib.suppress(OSError):
                runtime_file.unlink(missing_ok=True)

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
        payload = _extract_last_json_object(stdout_text)
        status = str(payload.get("status", "")).upper() if isinstance(payload, dict) else ""
        error_field = str(payload.get("error", "")).strip() if isinstance(payload, dict) else ""
        conv_id = payload.get("conversation_id") if isinstance(payload, dict) else None

        if exit_code != 0 or status == "ERROR":
            err_detail = (
                error_field or stderr_text or stdout_text or f"agy exited with code {exit_code}"
            )
            prefix = (
                f"Failed to resume Antigravity session '{request.resume_session_id}' "
                "(no new session was substituted): "
                if request.session_mode == "resume"
                else "Antigravity execution failed: "
            )
            return TurnResult(
                ok=False,
                session_id=conv_id if isinstance(conv_id, str) and conv_id else None,
                error=f"{prefix}{err_detail[:600]}",
                duration_ms=duration_ms,
                raw_exit_code=exit_code,
                stderr_snippet=stderr_text[:400] or None,
            )

        if not isinstance(payload, dict):
            return TurnResult(
                ok=False,
                error=f"Unexpected non-JSON output from Antigravity CLI: {stdout_text[:300]}",
                duration_ms=duration_ms,
                raw_exit_code=exit_code,
                stderr_snippet=stderr_text[:400] or None,
            )

        if (
            request.session_mode == "resume"
            and isinstance(conv_id, str)
            and conv_id
            and request.resume_session_id
            and conv_id != request.resume_session_id
        ):
            return TurnResult(
                ok=False,
                session_id=conv_id,
                error=(
                    f"Session continuity mismatch: requested Antigravity session "
                    f"'{request.resume_session_id}' but CLI returned '{conv_id}'."
                ),
                duration_ms=duration_ms,
                raw_exit_code=exit_code,
            )

        response_text = str(payload.get("response") or "").strip()
        denied = payload.get("denied_actions")
        denied_note = ""
        if isinstance(denied, list) and denied:
            names = [
                str(item.get("display_name") or item.get("action") or "tool")
                for item in denied
                if isinstance(item, dict)
            ]
            if names:
                denied_note = f"Denied headless actions: {', '.join(names)}"
        combined_stderr = (
            f"{denied_note} | {stderr_text}"
            if denied_note and stderr_text
            else denied_note or stderr_text
        )
        return TurnResult(
            ok=True,
            response_text=response_text,
            session_id=conv_id
            if isinstance(conv_id, str) and conv_id
            else request.resume_session_id,
            duration_ms=duration_ms,
            raw_exit_code=exit_code,
            stderr_snippet=combined_stderr[:400] or None,
        )


def _unwrap_agy_payload(parsed: dict) -> dict:
    if parsed.get("event") == "result" and isinstance(parsed.get("result"), dict):
        return parsed["result"]
    return parsed


def _extract_last_json_object(text: str) -> dict | None:
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return _unwrap_agy_payload(parsed) if isinstance(parsed, dict) else None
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
            if parsed.get("event") == "result" and isinstance(parsed.get("result"), dict):
                return parsed["result"]
            if last_dict is None:
                last_dict = parsed
        except json.JSONDecodeError:
            continue
    return last_dict

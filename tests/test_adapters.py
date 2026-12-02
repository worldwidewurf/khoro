"""Tests for native Claude Code and Antigravity adapters (command building & strict resume)."""

from __future__ import annotations

import json
from pathlib import Path

from ws_team.adapters.antigravity import AntigravityAdapter, parse_antigravity_stream_line
from ws_team.adapters.base import TurnRequest
from ws_team.adapters.claude_code import ClaudeCodeAdapter, parse_claude_stream_line
from ws_team.config import Settings


def _settings(tmp_path: Path) -> Settings:
    return Settings(db_path=tmp_path / "db.sqlite", default_workspace=tmp_path)


def test_claude_adapter_command_and_strict_resume(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(_settings(tmp_path), binary="claude")
    req = TurnRequest(
        agent_id="claude",
        prompt="hello",
        workspace_path=str(tmp_path),
        session_mode="resume",
        resume_session_id="sess-abc",
        permission_mode="accept_edits",
        add_dirs=["/tmp/wt-1"],
    )
    cmd = adapter.build_command(req, "/tmp/mcp.json")
    assert "--output-format" in cmd and "stream-json" in cmd and "--verbose" in cmd
    assert "--resume" in cmd and "sess-abc" in cmd
    assert "--mcp-config" in cmd and "/tmp/mcp.json" in cmd
    assert "--allowedTools" in cmd and "mcp__ws-team__*" in cmd
    assert "--permission-mode" in cmd and "acceptEdits" in cmd
    assert "--add-dir" in cmd and "/tmp/wt-1" in cmd

    # Plan mode grants read-only git/test inspection tools for peer review
    plan_cmd = adapter.build_command(
        TurnRequest(
            agent_id="claude",
            prompt="review",
            workspace_path=str(tmp_path),
            session_mode="resume",
            resume_session_id="sess-abc",
            permission_mode="plan",
        ),
        "/tmp/mcp.json",
    )
    assert "plan" in plan_cmd
    assert "Bash(git diff *)" in plan_cmd
    assert "Bash(pnpm test *)" in plan_cmd

    # Unrestricted mode maps to bypassPermissions
    unrestricted_cmd = adapter.build_command(
        TurnRequest(
            agent_id="claude",
            prompt="run",
            workspace_path=str(tmp_path),
            session_mode="resume",
            resume_session_id="sess-abc",
            permission_mode="unrestricted",
        ),
        "/tmp/mcp.json",
    )
    assert "bypassPermissions" in unrestricted_cmd

    # Successful multi-line stream-json resume
    stream_stdout = "\n".join(
        [
            json.dumps({"type": "system", "subtype": "init", "model": "claude-opus-5"}),
            json.dumps(
                {
                    "type": "result",
                    "session_id": "sess-abc",
                    "is_error": False,
                    "result": "Done",
                }
            ),
        ]
    )
    ok_res = adapter.parse_output(
        request=req,
        exit_code=0,
        stdout_text=stream_stdout,
        stderr_text="",
        duration_ms=120,
    )
    assert ok_res.ok is True
    assert ok_res.session_id == "sess-abc"
    assert ok_res.response_text == "Done"

    # Missing session must fail explicitly without substitution
    fail_res = adapter.parse_output(
        request=req,
        exit_code=1,
        stdout_text="No conversation found with session ID: sess-abc",
        stderr_text="",
        duration_ms=50,
    )
    assert fail_res.ok is False
    assert fail_res.error is not None
    assert "no new session was substituted" in fail_res.error

    # Unexpected session ID change on resume must also fail
    mismatch = adapter.parse_output(
        request=req,
        exit_code=0,
        stdout_text=json.dumps({"session_id": "sess-DIFFERENT", "is_error": False, "result": "Hi"}),
        stderr_text="",
        duration_ms=80,
    )
    assert mismatch.ok is False
    assert mismatch.error is not None
    assert "mismatch" in mismatch.error.lower()


def test_antigravity_adapter_command_and_strict_resume(tmp_path: Path) -> None:
    adapter = AntigravityAdapter(_settings(tmp_path), binary="agy")
    req = TurnRequest(
        agent_id="antigravity",
        prompt="review branch",
        workspace_path=str(tmp_path),
        session_mode="resume",
        resume_session_id="conv-xyz",
        permission_mode="plan",
    )
    cmd = adapter.build_command(req)
    assert "--output-format" in cmd and "stream-json" in cmd
    assert "--resume" in cmd and "conv-xyz" in cmd
    assert "--mode" in cmd and "plan" in cmd
    assert "--settings" in cmd
    settings_val = json.loads(cmd[cmd.index("--settings") + 1])
    assert "mcp(khoro/*)" in settings_val["permissions"]["allow"]
    assert "command(git)" in settings_val["permissions"]["allow"]
    assert "command(cd)" in settings_val["permissions"]["allow"]
    assert "command(grep)" in settings_val["permissions"]["allow"]
    assert "command(vitest)" in settings_val["permissions"]["allow"]
    assert "command(git push)" in settings_val["permissions"]["deny"]
    assert "command(git commit)" in settings_val["permissions"]["deny"]

    # accept_edits mode allows local dev commands while still denying git push
    edit_cmd = adapter.build_command(
        TurnRequest(
            agent_id="antigravity",
            prompt="fix bug",
            workspace_path=str(tmp_path),
            session_mode="resume",
            resume_session_id="conv-xyz",
            permission_mode="accept_edits",
        )
    )
    edit_settings = json.loads(edit_cmd[edit_cmd.index("--settings") + 1])
    assert "command(pnpm)" in edit_settings["permissions"]["allow"]
    assert "command(psql)" in edit_settings["permissions"]["allow"]
    assert "command(git commit)" not in edit_settings["permissions"]["deny"]
    assert "command(git push)" in edit_settings["permissions"]["deny"]

    # auto maps safely to accept-edits + full dev allow rules (avoids unsupported --mode auto fallback)
    auto_cmd = adapter.build_command(
        TurnRequest(
            agent_id="antigravity",
            prompt="code",
            workspace_path=str(tmp_path),
            session_mode="resume",
            resume_session_id="conv-xyz",
            permission_mode="auto",
        )
    )
    assert "--mode" in auto_cmd and auto_cmd[auto_cmd.index("--mode") + 1] == "accept-edits"

    # unrestricted opts in explicitly to --dangerously-skip-permissions
    unrestricted_cmd = adapter.build_command(
        TurnRequest(
            agent_id="antigravity",
            prompt="full",
            workspace_path=str(tmp_path),
            session_mode="resume",
            resume_session_id="conv-xyz",
            permission_mode="unrestricted",
        )
    )
    assert "--dangerously-skip-permissions" in unrestricted_cmd
    assert "--mode" not in unrestricted_cmd

    # Valid stream-json wrapped result output
    stream_stdout = "\n".join(
        [
            '{"event":"init","conversation_id":"conv-xyz","init":{"model":"Gemini 4 Neon"}}',
            json.dumps(
                {
                    "event": "result",
                    "result": {
                        "conversation_id": "conv-xyz",
                        "status": "SUCCESS",
                        "response": "Looks solid.",
                    },
                }
            ),
        ]
    )
    ok_res = adapter.parse_output(
        request=req,
        exit_code=0,
        stdout_text=stream_stdout,
        stderr_text="",
        duration_ms=200,
    )
    assert ok_res.ok is True
    assert ok_res.session_id == "conv-xyz"
    assert ok_res.response_text == "Looks solid."

    # Missing conversation error JSON
    err_res = adapter.parse_output(
        request=req,
        exit_code=1,
        stdout_text='error: conversation "conv-xyz" not found\n{"event":"result","result":{"conversation_id":"conv-xyz","status":"ERROR","error":"conversation not found"}}',
        stderr_text="",
        duration_ms=10,
    )
    assert err_res.ok is False
    assert err_res.error is not None
    assert "no new session was substituted" in err_res.error


def test_stream_json_progress_parsers_extract_tool_and_text_events() -> None:
    claude_tool = parse_claude_stream_line(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {
                                "command": "uv run pytest -q",
                                "description": "Run unit tests",
                            },
                        },
                        {
                            "type": "tool_use",
                            "name": "mcp__ws-team__ws_team_send_message",
                            "input": {"to_agent_id": "antigravity"},
                        },
                    ]
                },
            }
        )
    )
    assert len(claude_tool) == 2
    assert claude_tool[0].summary == "Bash: Run unit tests"
    assert claude_tool[0].detail == "uv run pytest -q"
    assert claude_tool[1].summary == "Khoro: ws_team_send_message"

    agy_tool = parse_antigravity_stream_line(
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_type": "tool",
                    "state": "ACTIVE",
                    "tool_name": "run_command",
                    "tool_info": {
                        "name": "run_command",
                        "parameters": {"CommandLine": "git show --stat d4c9b27"},
                    },
                },
            }
        )
    )
    assert len(agy_tool) == 1
    assert agy_tool[0].kind == "tool"
    assert "git show --stat d4c9b27" in agy_tool[0].summary

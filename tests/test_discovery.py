"""Tests for strictly read-only Claude Code and Antigravity session discovery."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from ws_team.discovery import (
    discover_antigravity_sessions,
    discover_claude_sessions,
    discover_codex_sessions,
    lookup_antigravity_session,
    lookup_claude_session,
    lookup_codex_session,
)


def test_discover_claude_sessions_reads_metadata_and_flags_protected(tmp_path: Path) -> None:
    proj = tmp_path / "-home-user-projects-demo"
    proj.mkdir()

    normal = proj / "11111111-1111-1111-1111-111111111111.jsonl"
    normal.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "attachment",
                        "sessionId": "11111111-1111-1111-1111-111111111111",
                        "cwd": "/home/user/projects/demo",
                        "gitBranch": "feat/auth",
                        "isSidechain": False,
                    }
                ),
                json.dumps(
                    {
                        "type": "user",
                        "message": {"role": "user", "content": "Review the auth middleware"},
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Subagent file should be skipped.
    (proj / "agent-sub-1.jsonl").write_text(
        json.dumps({"type": "user", "isSidechain": True}) + "\n", encoding="utf-8"
    )

    protected_proj = tmp_path / "-home-user-projects-protected-repo"
    protected_proj.mkdir()
    protected = protected_proj / "22222222-2222-2222-2222-222222222222.jsonl"
    protected.write_text(
        json.dumps(
            {
                "type": "user",
                "sessionId": "22222222-2222-2222-2222-222222222222",
                "cwd": "/home/user/projects/workspace/protected-repo",
                "customTitle": "Production pipeline",
                "isSidechain": False,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    found = discover_claude_sessions(tmp_path, protected_patterns=("protected-repo",))
    by_id = {s.session_id: s for s in found}
    assert "11111111-1111-1111-1111-111111111111" in by_id
    assert "22222222-2222-2222-2222-222222222222" in by_id
    assert len(by_id) == 2

    demo_s = by_id["11111111-1111-1111-1111-111111111111"]
    assert demo_s.title == "Review the auth middleware"
    assert demo_s.git_branch == "feat/auth"
    assert demo_s.protected_warning is None

    protected_s = by_id["22222222-2222-2222-2222-222222222222"]
    assert protected_s.title == "Production pipeline"
    assert protected_s.protected_warning is not None
    assert "protected-repo" in protected_s.protected_warning

    looked_up = lookup_claude_session(
        tmp_path,
        "22222222-2222-2222-2222-222222222222",
        protected_patterns=("protected-repo",),
    )
    assert looked_up is not None
    assert looked_up.workspace_path == "/home/user/projects/workspace/protected-repo"
    assert looked_up.title == "Production pipeline"
    assert lookup_claude_session(tmp_path, "../escape") is None


def test_discover_antigravity_sessions_reads_sqlite_readonly(tmp_path: Path) -> None:
    db_path = tmp_path / "conversation_summaries.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT '',
            preview TEXT NOT NULL DEFAULT '',
            step_count INTEGER NOT NULL DEFAULT 0,
            last_modified_time TEXT NOT NULL,
            workspace_uris TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT '',
            parent_conversation_id TEXT NOT NULL DEFAULT '',
            killed INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.executemany(
        """
        INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                "conv-main",
                "Workspace Study",
                "preview",
                42,
                "2026-12-02 03:00:00+00:00",
                '["file:///home/user/projects/workspace"]',
                "CASCADE_RUN_STATUS_IDLE",
                "",
                0,
            ),
            (
                "conv-child",
                "Subagent",
                "",
                3,
                "2026-12-02 03:05:00+00:00",
                '["file:///home/user/projects/workspace"]',
                "CASCADE_RUN_STATUS_IDLE",
                "conv-main",
                0,
            ),
            (
                "conv-protected",
                "",
                "Protected repo setup check",
                8,
                "2026-12-02 02:00:00+00:00",
                '["file:///home/user/projects/workspace/protected-repo"]',
                "CASCADE_RUN_STATUS_RUNNING",
                "",
                0,
            ),
        ],
    )
    conn.commit()
    conn.close()

    found = discover_antigravity_sessions(tmp_path, protected_patterns=("protected-repo",))
    assert [s.session_id for s in found] == ["conv-main", "conv-protected"]
    assert found[0].workspace_path == "/home/user/projects/workspace"
    assert found[0].step_count == 42
    assert found[0].status == "idle"
    assert found[1].status == "running"
    assert found[1].title == "Protected repo setup check"
    assert found[1].protected_warning is not None

    looked_up_agy = lookup_antigravity_session(
        tmp_path, "conv-protected", protected_patterns=("protected-repo",)
    )
    assert looked_up_agy is not None
    assert looked_up_agy.workspace_path == "/home/user/projects/workspace/protected-repo"
    assert lookup_antigravity_session(tmp_path, "../escape") is None


def test_discover_codex_sessions_reads_index_and_rollouts(tmp_path: Path) -> None:
    (tmp_path / "session_index.jsonl").write_text(
        json.dumps(
            {
                "id": "codex-sess-1",
                "thread_name": "Refactor API routes",
                "updated_at": "2026-12-02T12:00:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    rollout_dir = tmp_path / "sessions" / "2026" / "12" / "02"
    rollout_dir.mkdir(parents=True)
    (rollout_dir / "rollout-1.jsonl").write_text(
        json.dumps(
            {
                "type": "session_meta",
                "payload": {
                    "session_id": "codex-sess-1",
                    "cwd": "/home/user/projects/demo-app",
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    found = discover_codex_sessions(tmp_path)
    assert len(found) == 1
    assert found[0].session_id == "codex-sess-1"
    assert found[0].title == "Refactor API routes"
    assert found[0].workspace_path == "/home/user/projects/demo-app"

    looked = lookup_codex_session(tmp_path, "codex-sess-1")
    assert looked is not None
    assert looked.workspace_path == "/home/user/projects/demo-app"
    assert lookup_codex_session(tmp_path, "../escape") is None

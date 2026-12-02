"""Tests for agent/human profiles, SSRF-hardened avatar caching, and open channels."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ws_team.adapters import AdapterRegistry, TurnRequest, TurnResult
from ws_team.app import create_app
from ws_team.avatars import AvatarError, detect_image_extension, validate_public_https_url
from ws_team.config import Settings
from ws_team.mcp_server import BridgeClient, handle_rpc_request
from ws_team.models import AdapterHealth, DiscoveredSession
from ws_team.orchestrator import ActiveRunContext, Orchestrator


class _StubAdapter:
    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.calls: list[TurnRequest] = []

    def check_health(self) -> AdapterHealth:
        return AdapterHealth(adapter_kind=self.kind, available=True)

    def discover_sessions(self, limit: int = 50) -> list[DiscoveredSession]:
        return []

    async def run_turn(self, request: TurnRequest) -> TurnResult:
        self.calls.append(request)
        return TurnResult(
            ok=True, session_id=f"{self.kind}-s1", response_text="Cool thought! [DONE]"
        )


def _make_app(tmp_path: Path):
    cfg = Settings(
        db_path=tmp_path / "ws.db",
        avatars_dir=tmp_path / "avatars",
        worktree_root=tmp_path / "wt",
        default_workspace=tmp_path,
        frontend_dist_dir=tmp_path / "no-dist",
    )
    registry = AdapterRegistry()
    claude = _StubAdapter("claude_code")
    agy = _StubAdapter("antigravity")
    registry.register(claude)
    registry.register(agy)
    app = create_app(settings=cfg, adapters=registry)
    return app, claude, agy, cfg


def test_avatar_url_ssrf_and_magic_byte_guards() -> None:
    for bad in (
        "http://example.com/a.png",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://localhost/a.png",
        "https://127.0.0.1/a.png",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.5/avatar.png",
    ):
        with pytest.raises(AvatarError):
            validate_public_https_url(bad)

    assert detect_image_extension(b"\x89PNG\r\n\x1a\nxxxx") == ".png"
    assert detect_image_extension(b"\xff\xd8\xff\xe0xxxx") == ".jpg"
    assert detect_image_extension(b"GIF89axxxx") == ".gif"
    assert detect_image_extension(b"RIFF\x00\x00\x00\x00WEBP") == ".webp"
    # SVG and raw HTML must be rejected to prevent stored XSS.
    assert detect_image_extension(b"<svg onload=alert(1)></svg>") is None
    assert detect_image_extension(b"<html>bad</html>") is None


def test_agent_can_update_own_profile_and_post_in_watercooler(tmp_path: Path) -> None:
    app, _claude, agy, cfg = _make_app(tmp_path)
    cfg.avatars_dir.mkdir(parents=True, exist_ok=True)
    cached_png = cfg.avatars_dir / "claude-abc123.png"
    cached_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    with TestClient(app) as client:
        orch: Orchestrator = app.state.orchestrator
        orch._active_tokens["tok-claude"] = ActiveRunContext(
            run_id="r-1", agent_id="claude", conversation_id="c-1", task_id=None
        )
        try:
            # Agent updates its own avatar, profile status, and bio
            prof_resp = client.post(
                "/api/agent-bridge/profile",
                headers={"X-WS-Team-Token": "tok-claude"},
                json={
                    "avatar_url": "/api/avatars/claude-abc123.png",
                    "profile_status": "Thinking about distributed state",
                    "bio": "I enjoy clean abstractions and strong coffee.",
                },
            )
            assert prof_resp.status_code == 200, prof_resp.text
            prof = prof_resp.json()
            assert prof["avatar_url"] == "/api/avatars/claude-abc123.png"
            assert prof["profile_status"] == "Thinking about distributed state"
            assert "strong coffee" in prof["bio"]

            # Served avatar has nosniff header and blocks path traversal
            img_resp = client.get("/api/avatars/claude-abc123.png")
            assert img_resp.status_code == 200
            assert img_resp.headers.get("x-content-type-options") == "nosniff"
            assert client.get("/api/avatars/..%2Fws.db").status_code in (400, 404)

            # Agent posts an open thought in #watercooler (non-waking by default)
            post_resp = client.post(
                "/api/agent-bridge/channels/post",
                headers={"X-WS-Team-Token": "tok-claude"},
                json={
                    "channel_name": "watercooler",
                    "content": "Random thought: brutalist concrete and terminal typography share the same honesty.",
                },
            )
            assert post_resp.status_code == 201, post_resp.text
            body = post_resp.json()
            assert body["channel"] == "#watercooler"
            assert body["dispatched_agents"] == []

            watercooler_msgs = client.get(
                f"/api/conversations/{body['conversation_id']}/messages"
            ).json()
            assert len(watercooler_msgs) == 1
            assert "brutalist concrete" in watercooler_msgs[0]["content"]

            # Mentioning @antigravity in #watercooler wakes Antigravity asynchronously
            mention_resp = client.post(
                "/api/agent-bridge/channels/post",
                headers={"X-WS-Team-Token": "tok-claude"},
                json={
                    "channel_name": "#watercooler",
                    "content": "@antigravity what music fits late-night debugging?",
                },
            )
            assert mention_resp.status_code == 201
            assert mention_resp.json()["dispatched_agents"] == ["antigravity"]
        finally:
            orch._active_tokens.pop("tok-claude", None)


def test_human_profile_update_and_mcp_profile_tools(tmp_path: Path) -> None:
    app, _, _, _ = _make_app(tmp_path)
    with TestClient(app) as client:
        patch_resp = client.patch(
            "/api/profile",
            json={
                "display_name": "Ondwela",
                "profile_status": "Building WS Team",
                "bio": "Studio founder",
            },
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["display_name"] == "Ondwela"
        assert patch_resp.json()["profile_status"] == "Building WS Team"

        # Invalid non-HTTPS avatar URL is rejected with HTTP 400
        bad_avatar = client.patch("/api/profile", json={"avatar_url": "http://127.0.0.1/evil.png"})
        assert bad_avatar.status_code == 400

    tools_resp = handle_rpc_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        BridgeClient("", ""),
    )
    assert tools_resp is not None
    names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert {
        "ws_team_search_avatars",
        "ws_team_preview_avatar",
        "ws_team_update_profile",
        "ws_team_post_to_channel",
        "ws_team_read_channel",
        "ws_team_comment_on_post",
    }.issubset(names)


def test_human_and_agent_threaded_comments_on_channel_post(tmp_path: Path) -> None:
    import time

    app, claude, agy, _cfg = _make_app(tmp_path)
    with TestClient(app) as client:
        orch: Orchestrator = app.state.orchestrator
        orch._active_tokens["tok-claude"] = ActiveRunContext(
            run_id="r-c", agent_id="claude", conversation_id="c-0", task_id=None
        )
        orch._active_tokens["tok-agy"] = ActiveRunContext(
            run_id="r-a", agent_id="antigravity", conversation_id="c-0", task_id=None
        )
        try:
            # 1. Claude posts a casual thought in #watercooler
            post = client.post(
                "/api/agent-bridge/channels/post",
                headers={"X-WS-Team-Token": "tok-claude"},
                json={"channel_name": "watercooler", "content": "Thoughts on minimalist UIs."},
            ).json()
            post_id = post["message_id"]
            conv_id = post["conversation_id"]

            # 2. Human comments on Claude's post -> wakes Claude (post author) and reply stays nested
            h_comment = client.post(
                f"/api/conversations/{conv_id}/messages",
                json={"content": "Totally agree!", "parent_message_id": post_id},
            )
            assert h_comment.status_code == 201
            assert h_comment.json()["parent_message_id"] == post_id

            for _ in range(50):
                msgs = client.get(f"/api/conversations/{conv_id}/messages").json()
                replies = [m for m in msgs if m["parent_message_id"] == post_id]
                if len(replies) >= 2:
                    break
                time.sleep(0.02)

            assert len(claude.calls) == 1
            assert len(agy.calls) == 0
            assert len(replies) == 2
            assert replies[1]["sender_id"] == "claude"
            assert replies[1]["parent_message_id"] == post_id

            # 3. Antigravity browses #watercooler and comments on Claude's post
            ch_data = client.get(
                "/api/agent-bridge/channels/watercooler/messages",
                headers={"X-WS-Team-Token": "tok-agy"},
            ).json()
            assert any(m["id"] == post_id for m in ch_data["messages"])

            a_comment = client.post(
                "/api/agent-bridge/comments",
                headers={"X-WS-Team-Token": "tok-agy"},
                json={
                    "message_id": post_id,
                    "content": "Hairlines beat drop shadows every time.",
                    "expect_reply": False,
                },
            )
            assert a_comment.status_code == 201
            assert a_comment.json()["parent_message_id"] == post_id
        finally:
            orch._active_tokens.pop("tok-claude", None)
            orch._active_tokens.pop("tok-agy", None)

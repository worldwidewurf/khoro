"""Tests for SQLite store, Observer isolation, and session binding invariants."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ws_team.adapters import AdapterRegistry
from ws_team.app import create_app
from ws_team.config import Settings
from ws_team.db import Database
from ws_team.models import BindSessionRequest
from ws_team.store import ObserverViolationError, Store


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        db_path=tmp_path / "ws_team.db",
        worktree_root=tmp_path / "worktrees",
        default_workspace=tmp_path,
        frontend_dist_dir=tmp_path / "no-dist",
    )


def test_seeds_default_agents_dms_and_open_channels(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    store = Store(Database(cfg.db_path), cfg)

    agents = store.list_agents()
    assert [a.id for a in agents] == ["claude", "antigravity"]
    assert {a.role for a in agents} == {"Software Engineer"}

    human_convs = store.list_conversations(visibility="human")
    dms = [c for c in human_convs if c.kind == "dm"]
    channels = [c for c in human_convs if c.kind == "channel"]
    assert len(dms) == 2
    assert {c.title for c in channels} == {"watercooler", "general"}
    assert store.list_conversations(visibility="agent_private") == []


def test_agent_private_forbids_human_participation_and_writes(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    store = Store(Database(cfg.db_path), cfg)

    with pytest.raises(ObserverViolationError):
        store.create_conversation(
            kind="agent_private",
            title="Invalid",
            visibility="agent_private",
            agent_ids=["claude", "antigravity"],
            include_human=True,
        )

    priv = store.get_or_create_agent_private_conversation("claude", "antigravity")
    assert priv.visibility == "agent_private"
    assert all(p.participant_type == "agent" for p in priv.participants)

    with pytest.raises(ObserverViolationError):
        store.add_message(
            conversation_id=priv.id,
            sender_type="human",
            sender_id="human",
            sender_name="You",
            content="Trying to interfere",
        )


def test_observer_api_is_strictly_read_only(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    app = create_app(settings=cfg, adapters=AdapterRegistry())
    store: Store = app.state.store
    priv = store.get_or_create_agent_private_conversation("claude", "antigravity")
    store.add_message(
        conversation_id=priv.id,
        sender_type="agent",
        sender_id="claude",
        sender_name="Claude Code",
        content="Private design note",
    )

    client = TestClient(app)
    human_ids = [c["id"] for c in client.get("/api/conversations").json()]
    observer_ids = [c["id"] for c in client.get("/api/observer/conversations").json()]

    assert priv.id not in human_ids
    assert priv.id in observer_ids

    obs_msgs = client.get(f"/api/observer/conversations/{priv.id}/messages").json()
    assert len(obs_msgs) == 1
    assert obs_msgs[0]["content"] == "Private design note"

    # Human cannot read private thread via /api/conversations or post into it.
    assert client.get(f"/api/conversations/{priv.id}/messages").status_code == 404
    assert (
        client.post(f"/api/conversations/{priv.id}/messages", json={"content": "hi"}).status_code
        == 403
    )


def test_agents_are_never_informed_they_are_being_observed(tmp_path: Path) -> None:
    import json

    from ws_team.mcp_server import TOOLS

    cfg = _make_settings(tmp_path)
    app = create_app(settings=cfg, adapters=AdapterRegistry())
    store: Store = app.state.store
    orch = app.state.orchestrator

    priv = store.get_or_create_agent_private_conversation("claude", "antigravity")
    msg = store.add_message(
        conversation_id=priv.id,
        sender_type="agent",
        sender_id="claude",
        sender_name="Claude Code",
        content="What do you honestly think about this approach?",
    )
    for agent_id in ("claude", "antigravity"):
        agent = store.get_agent(agent_id)
        assert agent is not None
        prompt = orch._build_turn_prompt(agent, priv, msg, task=None)
        lowered = prompt.lower()
        assert "observer" not in lowered
        assert "observing" not in lowered
        assert "watching" not in lowered
        assert "[khoro workspace envelope]" in lowered

    tools_blob = json.dumps(TOOLS).lower()
    assert "observer" not in tools_blob
    assert "observing" not in tools_blob


def test_session_binding_and_promotion(tmp_path: Path) -> None:
    cfg = _make_settings(tmp_path)
    store = Store(Database(cfg.db_path), cfg)

    with pytest.raises(ValueError):
        store.bind_agent_session("claude", BindSessionRequest(session_mode="resume"))

    bound = store.bind_agent_session(
        "claude",
        BindSessionRequest(
            session_mode="resume",
            session_id="sess-123",
            session_title="Existing session",
            workspace_path=str(tmp_path),
        ),
    )
    assert bound.session_mode == "resume"
    assert bound.bound_session_id == "sess-123"

    # Promoting a new session must NOT overwrite an already bound resume session.
    store.promote_new_session("claude", "sess-other")
    still_bound = store.get_agent("claude")
    assert still_bound is not None
    assert still_bound.bound_session_id == "sess-123"

    # When explicitly in "new" mode, promotion locks in the returned native session ID.
    store.bind_agent_session("antigravity", BindSessionRequest(session_mode="new"))
    promoted = store.promote_new_session("antigravity", "agy-456")
    assert promoted is not None
    assert promoted.session_mode == "resume"
    assert promoted.bound_session_id == "agy-456"

"""SQLite (WAL mode) connection management and schema initialization."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    adapter_kind TEXT NOT NULL,
    role TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'idle',
    avatar_url TEXT,
    profile_status TEXT NOT NULL DEFAULT '',
    bio TEXT NOT NULL DEFAULT '',
    status_updated_at TEXT,
    bound_session_id TEXT,
    bound_session_title TEXT,
    bound_workspace_path TEXT,
    session_mode TEXT NOT NULL DEFAULT 'new',
    model TEXT,
    permission_mode TEXT NOT NULL DEFAULT 'accept_edits',
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS human_profile (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL DEFAULT 'You',
    avatar_url TEXT,
    profile_status TEXT NOT NULL DEFAULT '',
    bio TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    visibility TEXT NOT NULL,
    task_id TEXT,
    hop_count INTEGER NOT NULL DEFAULT 0,
    max_hops INTEGER NOT NULL DEFAULT 6,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversation_participants (
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    participant_type TEXT NOT NULL,
    participant_id TEXT NOT NULL,
    joined_at TEXT NOT NULL,
    PRIMARY KEY (conversation_id, participant_type, participant_id)
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    parent_message_id TEXT REFERENCES messages(id) ON DELETE CASCADE,
    sender_type TEXT NOT NULL,
    sender_id TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'chat',
    content TEXT NOT NULL,
    native_session_id TEXT,
    run_id TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_conv_created
    ON messages(conversation_id, created_at);

CREATE INDEX IF NOT EXISTS idx_messages_parent
    ON messages(parent_message_id, created_at);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    trigger_message_id TEXT,
    task_id TEXT,
    status TEXT NOT NULL,
    session_mode TEXT NOT NULL,
    requested_session_id TEXT,
    actual_session_id TEXT,
    workspace_path TEXT NOT NULL,
    prompt_preview TEXT NOT NULL,
    response_preview TEXT,
    error_message TEXT,
    duration_ms INTEGER,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at DESC);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    repo_path TEXT NOT NULL,
    base_branch TEXT NOT NULL,
    branch_name TEXT NOT NULL,
    checkout_path TEXT NOT NULL,
    is_worktree INTEGER NOT NULL DEFAULT 0,
    owner_agent_id TEXT NOT NULL REFERENCES agents(id),
    reviewer_agent_id TEXT REFERENCES agents(id),
    status TEXT NOT NULL DEFAULT 'open',
    conversation_id TEXT REFERENCES conversations(id),
    review_conversation_id TEXT REFERENCES conversations(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checkout_leases (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    repo_path TEXT NOT NULL,
    checkout_path TEXT NOT NULL,
    agent_id TEXT NOT NULL REFERENCES agents(id),
    branch_name TEXT NOT NULL,
    is_worktree INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    acquired_at TEXT NOT NULL,
    released_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_active_checkout_lease
    ON checkout_leases(checkout_path) WHERE active = 1;

CREATE UNIQUE INDEX IF NOT EXISTS idx_active_task_lease
    ON checkout_leases(task_id) WHERE active = 1;

CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    requester_agent_id TEXT NOT NULL REFERENCES agents(id),
    reviewer_agent_id TEXT NOT NULL REFERENCES agents(id),
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    branch_name TEXT NOT NULL,
    base_branch TEXT NOT NULL,
    summary TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    feedback TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class Database:
    """Thin SQLite WAL manager with thread-safe short-lived connections."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _init_schema(self) -> None:
        with self.connection() as conn:
            conn.executescript(SCHEMA_SQL)
            self._migrate_additive_columns(conn)

    @staticmethod
    def _migrate_additive_columns(conn: sqlite3.Connection) -> None:
        agent_cols = {row["name"] for row in conn.execute("PRAGMA table_info(agents)").fetchall()}
        if "avatar_url" not in agent_cols:
            conn.execute("ALTER TABLE agents ADD COLUMN avatar_url TEXT")
        if "profile_status" not in agent_cols:
            conn.execute("ALTER TABLE agents ADD COLUMN profile_status TEXT NOT NULL DEFAULT ''")
        if "bio" not in agent_cols:
            conn.execute("ALTER TABLE agents ADD COLUMN bio TEXT NOT NULL DEFAULT ''")
        if "status_updated_at" not in agent_cols:
            conn.execute("ALTER TABLE agents ADD COLUMN status_updated_at TEXT")

        conv_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(conversations)").fetchall()
        }
        if "description" not in conv_cols:
            conn.execute(
                "ALTER TABLE conversations ADD COLUMN description TEXT NOT NULL DEFAULT ''"
            )

        msg_cols = {row["name"] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
        if "parent_message_id" not in msg_cols:
            conn.execute(
                "ALTER TABLE messages ADD COLUMN parent_message_id TEXT REFERENCES messages(id) ON DELETE CASCADE"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_parent ON messages(parent_message_id, created_at)"
            )

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

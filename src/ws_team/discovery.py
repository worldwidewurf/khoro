"""Strictly read-only native session discovery for Claude Code and Google Antigravity."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

from ws_team.models import DiscoveredSession

_TAG_RE = re.compile(r"<[^>]+>")


def _protected_warning(
    workspace_path: str | None, protected_patterns: tuple[str, ...] = ()
) -> str | None:
    if not workspace_path or not protected_patterns:
        return None
    lower = workspace_path.lower()
    for token in protected_patterns:
        cleaned = token.strip().lower()
        if cleaned and cleaned in lower:
            return f"Protected workspace pattern matched ('{token}') — verify before binding."
    return None


def _clean_title(raw: str | None, fallback: str) -> str:
    if not raw:
        return fallback
    cleaned = _TAG_RE.sub(" ", raw)
    cleaned = " ".join(cleaned.split()).strip()
    if not cleaned:
        return fallback
    return cleaned[:96] + ("..." if len(cleaned) > 96 else "")


def _extract_claude_user_text(record: dict) -> str | None:
    msg = record.get("message")
    if not isinstance(msg, dict):
        return None
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        joined = " ".join(parts).strip()
        return joined or None
    return None


def discover_claude_sessions(
    projects_dir: Path,
    limit: int = 50,
    protected_patterns: tuple[str, ...] = (),
) -> list[DiscoveredSession]:
    """Read-only scan of ~/.claude/projects/*/*.jsonl."""
    if not projects_dir.exists():
        return []

    candidates: list[tuple[float, Path]] = []
    for project_folder in projects_dir.iterdir():
        if not project_folder.is_dir():
            continue
        try:
            for entry in project_folder.iterdir():
                if not entry.is_file() or entry.suffix != ".jsonl":
                    continue
                if entry.name.startswith("agent-"):
                    continue
                stat = entry.stat()
                candidates.append((stat.st_mtime, entry))
        except OSError:
            continue

    candidates.sort(key=lambda item: item[0], reverse=True)
    sessions: list[DiscoveredSession] = []

    for mtime, jsonl_path in candidates:
        if len(sessions) >= limit:
            break
        parsed = _parse_claude_session_file(jsonl_path, mtime, protected_patterns)
        if parsed is not None:
            sessions.append(parsed)

    return sessions


def _is_safe_session_id(session_id: str) -> bool:
    cleaned = session_id.strip()
    if not cleaned:
        return False
    return "/" not in cleaned and "\\" not in cleaned and ".." not in cleaned


def lookup_claude_session(
    projects_dir: Path,
    session_id: str,
    protected_patterns: tuple[str, ...] = (),
) -> DiscoveredSession | None:
    """Read-only lookup of a single Claude Code session by exact ID across all projects."""
    if not projects_dir.exists() or not _is_safe_session_id(session_id):
        return None
    target_name = f"{session_id.strip()}.jsonl"
    try:
        for project_folder in projects_dir.iterdir():
            if not project_folder.is_dir():
                continue
            candidate = project_folder / target_name
            if candidate.is_file():
                try:
                    mtime = candidate.stat().st_mtime
                except OSError:
                    continue
                parsed = _parse_claude_session_file(candidate, mtime, protected_patterns)
                if parsed is not None:
                    return parsed
    except OSError:
        return None
    return None


def _parse_claude_session_file(
    path: Path,
    mtime: float,
    protected_patterns: tuple[str, ...] = (),
) -> DiscoveredSession | None:
    session_id = path.stem
    cwd: str | None = None
    git_branch: str | None = None
    custom_title: str | None = None
    slug: str | None = None
    first_user_text: str | None = None
    is_sidechain_only = True
    saw_event = False

    try:
        size_bytes = path.stat().st_size
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for idx, line in enumerate(handle):
                if idx >= 250:
                    break
                if idx >= 80 and cwd and (custom_title or first_user_text):
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(data, dict):
                    continue
                saw_event = True
                if data.get("isSidechain") is False or "isSidechain" not in data:
                    is_sidechain_only = False
                if not session_id and isinstance(data.get("sessionId"), str):
                    session_id = data["sessionId"]
                if not cwd and isinstance(data.get("cwd"), str):
                    cwd = data["cwd"]
                if not git_branch and isinstance(data.get("gitBranch"), str):
                    git_branch = data["gitBranch"]
                if isinstance(data.get("customTitle"), str) and data["customTitle"].strip():
                    custom_title = data["customTitle"].strip()
                if not slug and isinstance(data.get("slug"), str):
                    slug = data["slug"]
                if not first_user_text and data.get("type") == "user":
                    text = _extract_claude_user_text(data)
                    if text and not text.startswith("<command-name>"):
                        first_user_text = text
    except OSError:
        return None

    if not saw_event or is_sidechain_only:
        return None

    fallback_title = slug or f"Session {session_id[:8]}"
    title = _clean_title(custom_title or first_user_text, fallback_title)
    modified_iso = datetime.fromtimestamp(mtime, tz=UTC).isoformat()

    return DiscoveredSession(
        adapter_kind="claude_code",
        session_id=session_id,
        title=title,
        workspace_path=cwd,
        git_branch=git_branch,
        status="idle",
        modified_at=modified_iso,
        size_bytes=size_bytes,
        protected_warning=_protected_warning(cwd, protected_patterns),
    )


def lookup_antigravity_session(
    data_dir: Path,
    session_id: str,
    protected_patterns: tuple[str, ...] = (),
) -> DiscoveredSession | None:
    """Read-only lookup of a single Antigravity conversation by exact ID."""
    if not _is_safe_session_id(session_id):
        return None
    db_path = data_dir / "conversation_summaries.db"
    if not db_path.exists():
        return None

    uri = f"file:{db_path}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=3.0)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                """
                SELECT conversation_id, title, preview, step_count,
                       last_modified_time, workspace_uris, status
                FROM conversation_summaries
                WHERE conversation_id = ?
                  AND COALESCE(killed, 0) = 0
                LIMIT 1
                """,
                (session_id.strip(),),
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None

    if not row:
        return None
    conv_id = row["conversation_id"]
    workspace = _parse_first_workspace_uri(row["workspace_uris"])
    raw_status = str(row["status"] or "")
    status = "running" if "RUNNING" in raw_status else "idle"
    title = _clean_title(
        row["title"] or row["preview"],
        f"Conversation {conv_id[:8]}",
    )
    return DiscoveredSession(
        adapter_kind="antigravity",
        session_id=conv_id,
        title=title,
        workspace_path=workspace,
        step_count=int(row["step_count"] or 0),
        status=status,
        modified_at=str(row["last_modified_time"]),
        protected_warning=_protected_warning(workspace, protected_patterns),
    )


def discover_antigravity_sessions(
    data_dir: Path,
    limit: int = 50,
    protected_patterns: tuple[str, ...] = (),
) -> list[DiscoveredSession]:
    """Read-only scan of ~/.gemini/antigravity-cli/conversation_summaries.db."""
    db_path = data_dir / "conversation_summaries.db"
    if not db_path.exists():
        return []

    sessions: list[DiscoveredSession] = []
    uri = f"file:{db_path}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=3.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT conversation_id, title, preview, step_count,
                       last_modified_time, workspace_uris, status
                FROM conversation_summaries
                WHERE COALESCE(parent_conversation_id, '') = ''
                  AND COALESCE(killed, 0) = 0
                ORDER BY last_modified_time DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []

    for row in rows:
        conv_id = row["conversation_id"]
        workspace = _parse_first_workspace_uri(row["workspace_uris"])
        raw_status = str(row["status"] or "")
        status = "running" if "RUNNING" in raw_status else "idle"
        title = _clean_title(
            row["title"] or row["preview"],
            f"Conversation {conv_id[:8]}",
        )
        sessions.append(
            DiscoveredSession(
                adapter_kind="antigravity",
                session_id=conv_id,
                title=title,
                workspace_path=workspace,
                step_count=int(row["step_count"] or 0),
                status=status,
                modified_at=str(row["last_modified_time"]),
                protected_warning=_protected_warning(workspace, protected_patterns),
            )
        )
    return sessions


def _parse_first_workspace_uri(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        uris = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(uris, list) or not uris:
        return None
    first = uris[0]
    if not isinstance(first, str):
        return None
    if first.startswith("file://"):
        return unquote(urlparse(first).path)
    return first


def discover_codex_sessions(
    codex_home: Path,
    limit: int = 50,
    protected_patterns: tuple[str, ...] = (),
) -> list[DiscoveredSession]:
    """Read-only scan of ~/.codex/session_index.jsonl and ~/.codex/sessions/*/*/*/*.jsonl."""
    index_path = codex_home / "session_index.jsonl"
    titles_by_id: dict[str, tuple[str, str]] = {}
    if index_path.is_file():
        try:
            with index_path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    line = line.strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    sid = row.get("id")
                    if isinstance(sid, str) and sid.strip():
                        titles_by_id[sid.strip()] = (
                            str(row.get("thread_name") or "").strip(),
                            str(row.get("updated_at") or "").strip(),
                        )
        except OSError:
            pass

    sessions_dir = codex_home / "sessions"
    cwd_by_id: dict[str, tuple[str | None, float, int]] = {}
    if sessions_dir.is_dir():
        try:
            files = sorted(
                sessions_dir.rglob("*.jsonl"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for path in files[: max(limit * 3, 120)]:
                parsed = _peek_codex_rollout(path)
                if parsed is None:
                    continue
                sid, cwd, mtime, size_bytes = parsed
                if sid not in cwd_by_id:
                    cwd_by_id[sid] = (cwd, mtime, size_bytes)
        except OSError:
            pass

    all_ids = list(dict.fromkeys([*titles_by_id.keys(), *cwd_by_id.keys()]))
    results: list[DiscoveredSession] = []
    for sid in all_ids:
        raw_title, updated_at = titles_by_id.get(sid, ("", ""))
        cwd, mtime, size_bytes = cwd_by_id.get(sid, (None, 0.0, 0))
        modified_iso = updated_at or (
            datetime.fromtimestamp(mtime, tz=UTC).isoformat()
            if mtime
            else datetime.now(UTC).isoformat()
        )
        results.append(
            DiscoveredSession(
                adapter_kind="codex",
                session_id=sid,
                title=_clean_title(raw_title, f"Codex {sid[:8]}"),
                workspace_path=cwd,
                status="idle",
                modified_at=modified_iso,
                size_bytes=size_bytes or None,
                protected_warning=_protected_warning(cwd, protected_patterns),
            )
        )
    results.sort(key=lambda s: s.modified_at, reverse=True)
    return results[:limit]


def lookup_codex_session(
    codex_home: Path,
    session_id: str,
    protected_patterns: tuple[str, ...] = (),
) -> DiscoveredSession | None:
    if not _is_safe_session_id(session_id):
        return None
    target = session_id.strip()
    for item in discover_codex_sessions(
        codex_home, limit=200, protected_patterns=protected_patterns
    ):
        if item.session_id == target:
            return item
    return None


def _peek_codex_rollout(path: Path) -> tuple[str, str | None, float, int] | None:
    try:
        stat = path.stat()
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for idx, line in enumerate(handle):
                if idx >= 10:
                    break
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if data.get("type") == "session_meta" and isinstance(data.get("payload"), dict):
                    payload = data["payload"]
                    sid = payload.get("session_id") or payload.get("id")
                    if isinstance(sid, str) and sid.strip():
                        cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
                        return sid.strip(), cwd, stat.st_mtime, stat.st_size
    except OSError:
        return None
    return None


def discover_hermes_sessions(
    hermes_home: Path,
    limit: int = 50,
    protected_patterns: tuple[str, ...] = (),
) -> list[DiscoveredSession]:
    """Best-effort read-only scan of ~/.hermes/state.db if present."""
    db_path = hermes_home / "state.db"
    if not db_path.is_file():
        return []
    uri = f"file:{db_path}?mode=ro"
    sessions: list[DiscoveredSession] = []
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=3.0)
        conn.row_factory = sqlite3.Row
        try:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "sessions" not in tables:
                return []
            cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
            id_col = "id" if "id" in cols else ("session_id" if "session_id" in cols else None)
            if not id_col:
                return []
            title_col = "title" if "title" in cols else None
            cwd_col = "cwd" if "cwd" in cols else ("working_dir" if "working_dir" in cols else None)
            ts_col = (
                "updated_at"
                if "updated_at" in cols
                else ("created_at" if "created_at" in cols else None)
            )
            select_cols = [id_col]
            if title_col:
                select_cols.append(title_col)
            if cwd_col:
                select_cols.append(cwd_col)
            if ts_col:
                select_cols.append(ts_col)
            order = f"ORDER BY {ts_col} DESC" if ts_col else ""
            rows = conn.execute(
                f"SELECT {', '.join(select_cols)} FROM sessions {order} LIMIT ?",
                (limit,),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []

    for row in rows:
        sid = str(row[id_col] or "").strip()
        if not sid:
            continue
        title = _clean_title(
            str(row[title_col]) if title_col and row[title_col] else None, f"Hermes {sid[:8]}"
        )
        cwd = str(row[cwd_col]) if cwd_col and row[cwd_col] else None
        modified = str(row[ts_col]) if ts_col and row[ts_col] else datetime.now(UTC).isoformat()
        sessions.append(
            DiscoveredSession(
                adapter_kind="hermes",
                session_id=sid,
                title=title,
                workspace_path=cwd,
                status="idle",
                modified_at=modified,
                protected_warning=_protected_warning(cwd, protected_patterns),
            )
        )
    return sessions

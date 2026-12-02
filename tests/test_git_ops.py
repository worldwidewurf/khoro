"""Tests for Git branch policies, dirty-tree preservation, worktree isolation, and cleanup."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ws_team.config import Settings
from ws_team.db import Database
from ws_team.git_ops import (
    GitPolicyError,
    cleanup_task_worktree,
    get_branch_diff_summary,
    is_protected_branch,
    prepare_task_checkout,
)
from ws_team.store import LeaseConflictError, Store


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "WS Dev")
    (repo / "app.txt").write_text("v1\n", encoding="utf-8")
    _git(repo, "add", "app.txt")
    _git(repo, "commit", "-m", "init")


def test_protected_branch_guard_and_clean_in_place_branch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    cfg = Settings(
        db_path=tmp_path / "db.sqlite", worktree_root=tmp_path / "wt", default_workspace=repo
    )

    assert is_protected_branch("main", cfg) is True
    assert is_protected_branch("release/1.2", cfg) is True
    assert is_protected_branch("ws-team/claude/auth", cfg) is False

    prepared = prepare_task_checkout(
        repo_path=repo,
        agent_id="claude",
        title="Add auth helper",
        branch_slug=None,
        base_branch="main",
        active_leases=[],
        settings=cfg,
    )
    assert prepared.is_worktree is False
    assert prepared.branch_name == "ws-team/claude/add-auth-helper"
    assert _git(repo, "branch", "--show-current") == "ws-team/claude/add-auth-helper"


def test_preserves_uncommitted_work_with_temporary_worktree_and_clean_removal(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    # Simulate user's uncommitted work on main
    (repo / "app.txt").write_text("dirty human edit\n", encoding="utf-8")
    (repo / "scratch.txt").write_text("untracked\n", encoding="utf-8")

    cfg = Settings(
        db_path=tmp_path / "db.sqlite", worktree_root=tmp_path / "wt", default_workspace=repo
    )
    prepared = prepare_task_checkout(
        repo_path=repo,
        agent_id="claude",
        title="Fix parser",
        branch_slug=None,
        base_branch="main",
        active_leases=[],
        settings=cfg,
    )
    assert prepared.is_worktree is True
    assert prepared.checkout_path != repo
    # Human's dirty tree on main is completely preserved!
    assert _git(repo, "branch", "--show-current") == "main"
    assert (repo / "app.txt").read_text(encoding="utf-8") == "dirty human edit\n"
    assert (repo / "scratch.txt").exists()

    # Agent commits inside isolated worktree
    (prepared.checkout_path / "feature.txt").write_text("implemented\n", encoding="utf-8")
    _git(prepared.checkout_path, "add", "feature.txt")
    _git(prepared.checkout_path, "commit", "-m", "feat: parser fix")

    diff = get_branch_diff_summary(
        task_id="t1",
        repo_path=repo,
        checkout_path=prepared.checkout_path,
        base_branch="main",
        branch_name=prepared.branch_name,
    )
    assert diff.commit_count == 1
    assert "feature.txt" in diff.diff_stat
    assert "merge --no-ff" in diff.merge_command

    # Dirty worktree blocks non-forced cleanup
    (prepared.checkout_path / "wip.txt").write_text("wip", encoding="utf-8")
    with pytest.raises(GitPolicyError):
        cleanup_task_worktree(repo, prepared.checkout_path, force=False)

    # Clean worktree removes directory while keeping branch & commit intact
    (prepared.checkout_path / "wip.txt").unlink()
    cleanup_task_worktree(repo, prepared.checkout_path, force=False)
    assert not prepared.checkout_path.exists()
    assert _git(repo, "rev-list", "--count", f"main..{prepared.branch_name}") == "1"


def test_atomic_single_writer_checkout_lease_enforced(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    cfg = Settings(
        db_path=tmp_path / "db.sqlite", worktree_root=tmp_path / "wt", default_workspace=repo
    )
    store = Store(Database(cfg.db_path), cfg)

    store.create_task_with_lease(
        title="Task 1",
        description="",
        repo_path=str(repo),
        base_branch="main",
        branch_name="ws-team/claude/task-1",
        checkout_path=str(repo),
        is_worktree=False,
        owner_agent_id="claude",
        reviewer_agent_id=None,
        conversation_id=None,
    )

    with pytest.raises(LeaseConflictError):
        store.create_task_with_lease(
            title="Task 2",
            description="",
            repo_path=str(repo),
            base_branch="main",
            branch_name="ws-team/antigravity/task-2",
            checkout_path=str(repo),
            is_worktree=False,
            owner_agent_id="antigravity",
            reviewer_agent_id=None,
            conversation_id=None,
        )

"""Application configuration loaded from environment variables."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="WS_TEAM_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "127.0.0.1"
    port: int = 4310
    db_path: Path = Field(default_factory=lambda: _project_root() / "data" / "ws_team.db")
    avatars_dir: Path = Field(default_factory=lambda: _project_root() / "data" / "avatars")
    worktree_root: Path = Field(default_factory=lambda: _project_root() / "data" / "worktrees")
    default_workspace: Path = Field(default_factory=_project_root)
    max_agent_hops: int = Field(default=6, ge=1, le=20)
    claude_projects_dir: Path = Field(default_factory=lambda: Path.home() / ".claude" / "projects")
    antigravity_data_dir: Path = Field(
        default_factory=lambda: Path.home() / ".gemini" / "antigravity-cli"
    )
    codex_home_dir: Path = Field(default_factory=lambda: Path.home() / ".codex")
    hermes_home_dir: Path = Field(default_factory=lambda: Path.home() / ".hermes")
    protected_branches: tuple[str, ...] = (
        "main",
        "master",
        "develop",
        "production",
        "prod",
    )
    protected_branch_prefixes: tuple[str, ...] = ("release/", "hotfix/")
    protected_workspace_patterns: tuple[str, ...] = ()
    frontend_dist_dir: Path = Field(default_factory=lambda: _project_root() / "frontend" / "dist")

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

"""Git branch policy, worktree isolation, diff inspection, and dirty-tree protection."""

from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ws_team.config import Settings
from ws_team.models import CheckoutLeaseRecord, TaskDiffSummary

_SLUG_RE = re.compile(r"[^a-z0-9]+")


class GitPolicyError(ValueError):
    """Raised when an operation violates repository safety or branch policy."""


@dataclass(slots=True)
class RepoState:
    root: Path
    current_branch: str
    default_branch: str
    has_uncommitted_changes: bool


@dataclass(slots=True)
class PreparedCheckout:
    repo_root: Path
    base_branch: str
    branch_name: str
    checkout_path: Path
    is_worktree: bool
    reason: str


def _run_git(cwd: Path, args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if check and proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip() or f"git {' '.join(args)} failed"
        raise GitPolicyError(msg)
    return proc


def slugify(text: str, max_len: int = 40) -> str:
    cleaned = _SLUG_RE.sub("-", text.lower()).strip("-")
    if not cleaned:
        cleaned = "task"
    return cleaned[:max_len].strip("-") or "task"


def is_protected_branch(branch: str, settings: Settings, default_branch: str | None = None) -> bool:
    normalized = branch.strip()
    if normalized in settings.protected_branches:
        return True
    if default_branch and normalized == default_branch:
        return True
    return any(normalized.startswith(prefix) for prefix in settings.protected_branch_prefixes)


def make_agent_branch_name(
    agent_id: str,
    slug_source: str,
    settings: Settings,
    default_branch: str | None = None,
) -> str:
    agent_slug = slugify(agent_id, max_len=24)
    task_slug = slugify(slug_source, max_len=40)
    candidate = f"ws-team/{agent_slug}/{task_slug}"
    if is_protected_branch(candidate, settings, default_branch):
        raise GitPolicyError(f"Refusing to use protected branch '{candidate}'.")
    return candidate


def inspect_repo(repo_path: str | Path) -> RepoState:
    path = Path(repo_path).expanduser().resolve()
    if not path.is_dir():
        raise GitPolicyError(f"Repository path does not exist: {path}")

    top = _run_git(path, ["rev-parse", "--show-toplevel"]).stdout.strip()
    root = Path(top).resolve()

    cur_proc = _run_git(root, ["branch", "--show-current"], check=False)
    current_branch = cur_proc.stdout.strip() or "HEAD"

    status_proc = _run_git(root, ["status", "--porcelain"], check=False)
    has_uncommitted = bool(status_proc.stdout.strip())

    default_branch = _detect_default_branch(root, current_branch)
    return RepoState(
        root=root,
        current_branch=current_branch,
        default_branch=default_branch,
        has_uncommitted_changes=has_uncommitted,
    )


def _detect_default_branch(root: Path, fallback: str) -> str:
    sym = _run_git(root, ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], check=False)
    if sym.returncode == 0 and sym.stdout.strip():
        ref = sym.stdout.strip()
        if "/" in ref:
            return ref.split("/", 1)[1]
        return ref
    for candidate in ("main", "master"):
        verify = _run_git(
            root, ["show-ref", "--verify", "--quiet", f"refs/heads/{candidate}"], check=False
        )
        if verify.returncode == 0:
            return candidate
    return fallback if fallback != "HEAD" else "main"


def _branch_exists(root: Path, branch_name: str) -> bool:
    proc = _run_git(
        root, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}"], check=False
    )
    return proc.returncode == 0


def _repo_has_commits(root: Path) -> bool:
    proc = _run_git(root, ["rev-parse", "--verify", "HEAD"], check=False)
    return proc.returncode == 0


def prepare_task_checkout(
    *,
    repo_path: str | Path,
    agent_id: str,
    title: str,
    branch_slug: str | None,
    base_branch: str | None,
    active_leases: list[CheckoutLeaseRecord],
    settings: Settings,
    force_worktree: bool = False,
) -> PreparedCheckout:
    """Prepare a safe identifiable branch checkout, using a temporary worktree when needed."""
    state = inspect_repo(repo_path)
    if not _repo_has_commits(state.root):
        raise GitPolicyError(
            f"Repository '{state.root}' has no commits yet. Create an initial commit before assigning agent tasks."
        )

    resolved_base = (base_branch or state.default_branch).strip()
    if not _branch_exists(state.root, resolved_base):
        raise GitPolicyError(f"Base branch '{resolved_base}' does not exist in '{state.root}'.")

    branch_name = make_agent_branch_name(
        agent_id, branch_slug or title, settings, default_branch=state.default_branch
    )
    if is_protected_branch(branch_name, settings, default_branch=state.default_branch):
        raise GitPolicyError(
            f"Agents cannot implement directly on protected branch '{branch_name}'."
        )

    # Ensure unique branch name if an existing branch already belongs to another active lease.
    leased_branches = {lease.branch_name for lease in active_leases}
    if branch_name in leased_branches:
        suffix = hashlib.sha1(f"{agent_id}:{title}:{len(active_leases)}".encode()).hexdigest()[:6]
        branch_name = f"{branch_name}-{suffix}"

    reasons: list[str] = []
    if force_worktree:
        reasons.append("worktree explicitly requested")
    if state.has_uncommitted_changes:
        reasons.append("main checkout has uncommitted changes (preserved untouched)")
    if active_leases:
        reasons.append("another active task lease exists on this repository")

    use_worktree = bool(reasons)
    if not use_worktree:
        if _branch_exists(state.root, branch_name):
            _run_git(state.root, ["checkout", branch_name])
        else:
            _run_git(state.root, ["checkout", "-b", branch_name, resolved_base])
        return PreparedCheckout(
            repo_root=state.root,
            base_branch=resolved_base,
            branch_name=branch_name,
            checkout_path=state.root,
            is_worktree=False,
            reason="clean repository with no concurrent leases — switched in-place to agent branch",
        )

    repo_hash = hashlib.sha1(str(state.root).encode()).hexdigest()[:8]
    wt_parent = settings.worktree_root.expanduser().resolve() / f"{state.root.name}-{repo_hash}"
    wt_parent.mkdir(parents=True, exist_ok=True)
    wt_dir_name = slugify(branch_name.replace("/", "-"), max_len=64)
    wt_path = wt_parent / wt_dir_name
    counter = 2
    while wt_path.exists():
        wt_path = wt_parent / f"{wt_dir_name}-{counter}"
        counter += 1

    if _branch_exists(state.root, branch_name):
        _run_git(state.root, ["worktree", "add", str(wt_path), branch_name])
    else:
        _run_git(state.root, ["worktree", "add", "-b", branch_name, str(wt_path), resolved_base])

    return PreparedCheckout(
        repo_root=state.root,
        base_branch=resolved_base,
        branch_name=branch_name,
        checkout_path=wt_path,
        is_worktree=True,
        reason="; ".join(reasons),
    )


def cleanup_task_worktree(
    repo_path: str | Path, checkout_path: str | Path, *, force: bool = False
) -> None:
    """Remove a temporary task worktree while preserving its commits and branch."""
    repo_root = Path(repo_path).resolve()
    wt = Path(checkout_path).resolve()
    if wt == repo_root:
        raise GitPolicyError("Cannot remove the primary repository checkout.")
    if not wt.exists():
        _run_git(repo_root, ["worktree", "prune"], check=False)
        return

    status = _run_git(wt, ["status", "--porcelain"], check=False).stdout.strip()
    if status and not force:
        raise GitPolicyError(
            "Worktree has uncommitted changes. Commit them or explicitly force cleanup."
        )

    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    args.append(str(wt))
    _run_git(repo_root, args)
    _run_git(repo_root, ["worktree", "prune"], check=False)


def get_branch_diff_summary(
    *,
    task_id: str,
    repo_path: str | Path,
    checkout_path: str | Path,
    base_branch: str,
    branch_name: str,
) -> TaskDiffSummary:
    repo_root = Path(repo_path).resolve()
    wt = Path(checkout_path).resolve()

    count_proc = _run_git(
        repo_root, ["rev-list", "--count", f"{base_branch}..{branch_name}"], check=False
    )
    commit_count = (
        int(count_proc.stdout.strip())
        if count_proc.returncode == 0 and count_proc.stdout.strip().isdigit()
        else 0
    )

    diff_proc = _run_git(
        repo_root, ["diff", "--stat", f"{base_branch}...{branch_name}"], check=False
    )
    diff_stat = diff_proc.stdout.strip() or "(no committed diff against base branch yet)"

    uncommitted = ""
    if wt.exists():
        st_proc = _run_git(wt, ["status", "--short"], check=False)
        uncommitted = st_proc.stdout.strip()

    merge_cmd = f"git -C {repo_root} checkout {base_branch} && git -C {repo_root} merge --no-ff {branch_name}"
    return TaskDiffSummary(
        task_id=task_id,
        branch_name=branch_name,
        base_branch=base_branch,
        commit_count=commit_count,
        diff_stat=diff_stat,
        uncommitted_changes=uncommitted,
        merge_command=merge_cmd,
    )

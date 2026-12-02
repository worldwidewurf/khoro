"""Live milestone verifier: spins up WS Team on an isolated /tmp DB and verifies:
1. Native session discovery for Claude Code and Antigravity (read-only).
2. Human -> Claude Code -> private Antigravity conversation -> Observer visibility -> Claude resume.
3. Clean teardown of temporary /tmp workspace and disposable probe sessions.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

PORT = 4319
BASE_URL = f"http://127.0.0.1:{PORT}"


def wait_for_health(client: httpx.Client, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            resp = client.get("/api/health")
            if resp.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    raise RuntimeError("WS Team server did not become healthy in time.")


def wait_for_runs_settled(client: httpx.Client, min_completed: int, timeout: float = 240.0) -> list[dict]:
    deadline = time.monotonic() + timeout
    last_runs: list[dict] = []
    while time.monotonic() < deadline:
        runs = client.get("/api/runs").json()
        last_runs = runs
        active = [r for r in runs if r["status"] in ("queued", "running")]
        completed = [r for r in runs if r["status"] == "completed"]
        failed = [r for r in runs if r["status"] == "failed"]
        if failed:
            raise RuntimeError(f"Run failed: {json.dumps(failed, indent=2)}")
        if not active and len(completed) >= min_completed:
            return runs
        time.sleep(1.0)
    raise TimeoutError(f"Timed out waiting for runs to settle. Last runs: {json.dumps(last_runs, indent=2)}")


def main() -> int:
    tmp_dir = Path(tempfile.mkdtemp(prefix="ws-team-e2e-"))
    workspace = tmp_dir / "workspace"
    workspace.mkdir()
    (workspace / "notes.txt").write_text(
        "WS Team uses Server-Sent Events (SSE) for real-time updates to Messages, Observer, and Activity.\n",
        encoding="utf-8",
    )

    env = dict(os.environ)
    env["WS_TEAM_HOST"] = "127.0.0.1"
    env["WS_TEAM_PORT"] = str(PORT)
    env["WS_TEAM_DB_PATH"] = str(tmp_dir / "ws_team.db")
    env["WS_TEAM_WORKTREE_ROOT"] = str(tmp_dir / "worktrees")
    env["WS_TEAM_DEFAULT_WORKSPACE"] = str(workspace)
    env["WS_TEAM_MAX_AGENT_HOPS"] = "3"

    server = subprocess.Popen(
        [sys.executable, "-m", "ws_team.cli", "serve", "--host", "127.0.0.1", "--port", str(PORT)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    agy_session_to_clean: str | None = None
    try:
        with httpx.Client(base_url=BASE_URL, timeout=20.0) as client:
            wait_for_health(client)
            print("[OK] Server healthy on", BASE_URL)

            # 1. Verify UI serves index.html
            root_resp = client.get("/")
            assert root_resp.status_code == 200 and "Khoro" in root_resp.text
            print("[OK] Maano Instrument SPA served at /")

            # 2. Verify read-only discovery works
            claude_sessions = client.get("/api/sessions/discover", params={"adapter_kind": "claude_code", "limit": 5}).json()
            agy_sessions = client.get("/api/sessions/discover", params={"adapter_kind": "antigravity", "limit": 5}).json()
            print(f"[OK] Discovery: {len(claude_sessions)} Claude session(s), {len(agy_sessions)} Antigravity session(s)")

            # 3. Bind fast low-cost models on a disposable /tmp workspace
            agy_model = os.environ.get("WS_TEAM_VERIFY_AGY_MODEL") or None
            client.post(
                "/api/agents/claude/session",
                json={
                    "session_mode": "new",
                    "workspace_path": str(workspace),
                    "model": "haiku",
                    "permission_mode": "accept_edits",
                },
            ).raise_for_status()
            client.post(
                "/api/agents/antigravity/session",
                json={
                    "session_mode": "new",
                    "workspace_path": str(workspace),
                    "model": agy_model,
                    "permission_mode": "accept_edits",
                },
            ).raise_for_status()

            # 4. Send real Human -> Claude DM instructing Claude to privately ask Antigravity
            convs = client.get("/api/conversations").json()
            claude_dm = next(
                c
                for c in convs
                if c["kind"] == "dm"
                and any(p["participant_id"] == "claude" for p in c["participants"])
            )
            prompt = (
                "Call the MCP tool `ws_team_send_message` with `to_agent_id: \"antigravity\"` and ask "
                "Antigravity in one short sentence to check `notes.txt` in the workspace and confirm "
                "what realtime transport WS Team uses. Keep your own reply to me to one short sentence."
            )
            client.post(f"/api/conversations/{claude_dm['id']}/messages", json={"content": prompt}).raise_for_status()
            print("[OK] Sent human DM to Claude Code; waiting for genuine async Claude -> Antigravity -> Claude exchange...")

            # Expect at least 2 completed runs (Claude initial + Antigravity reply; Claude follow-up is 3rd)
            runs = wait_for_runs_settled(client, min_completed=2, timeout=240.0)
            print(f"[OK] Settled with {len(runs)} completed run(s):")
            for r in reversed(runs):
                print(
                    f"     - agent={r['agent_id']} mode={r['session_mode']} "
                    f"session={(r['actual_session_id'] or '')[:10]} status={r['status']} "
                    f"duration={r['duration_ms']}ms"
                )

            agents = {a["id"]: a for a in client.get("/api/agents").json()}
            agy_session_to_clean = agents["antigravity"].get("bound_session_id")
            assert agents["claude"]["session_mode"] == "resume" and agents["claude"]["bound_session_id"]
            assert agents["antigravity"]["session_mode"] == "resume" and agents["antigravity"]["bound_session_id"]

            obs_convs = client.get("/api/observer/conversations").json()
            assert len(obs_convs) >= 1, "Expected private Claude <-> Antigravity thread in Observer!"
            obs_msgs = client.get(f"/api/observer/conversations/{obs_convs[0]['id']}/messages").json()
            senders = [m["sender_id"] for m in obs_msgs]
            print(f"[OK] Observer captured private thread '{obs_convs[0]['title']}' with senders={senders}:")
            for m in obs_msgs:
                print(f"     [{m['sender_name']} | session={(m['native_session_id'] or '')[:8]}]: {m['content'][:160]}")

            assert "claude" in senders and "antigravity" in senders, f"Expected both agents in Observer thread, got {senders}"

            # 5. Verify Observer read-only guard on live server
            ro_attempt = client.post(
                f"/api/conversations/{obs_convs[0]['id']}/messages",
                json={"content": "should be rejected"},
            )
            assert ro_attempt.status_code == 403, f"Expected 403 on human write to Observer thread, got {ro_attempt.status_code}"
            print("[OK] Observer read-only guard enforced (HTTP 403)")

            print("\nLIVE MILESTONE VERIFICATION PASSED.")
            return 0
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
        if agy_session_to_clean:
            subprocess.run(
                ["agy", "conversations", "clean", "--yes", agy_session_to_clean],
                check=False,
                capture_output=True,
            )
        encoded = "-" + str(workspace).lstrip("/").replace("/", "-")
        claude_probe_dir = Path.home() / ".claude" / "projects" / encoded
        shutil.rmtree(claude_probe_dir, ignore_errors=True)
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())

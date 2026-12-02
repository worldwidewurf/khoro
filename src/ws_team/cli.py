"""WS Team CLI: server, MCP stdio bridge, health diagnostics, and agent helper subcommands."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

import uvicorn

from ws_team.adapters import build_default_registry
from ws_team.app import create_app
from ws_team.config import Settings
from ws_team.mcp_server import BridgeClient, serve_stdio


def _cmd_serve(args: argparse.Namespace) -> int:
    settings = Settings()
    if args.host:
        settings.host = args.host
    if args.port:
        settings.port = args.port
    app = create_app(settings=settings)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")
    return 0


def _cmd_doctor(_args: argparse.Namespace) -> int:
    settings = Settings()
    registry = build_default_registry(settings)
    report = {
        "db_path": str(settings.db_path),
        "default_workspace": str(settings.default_workspace),
        "adapters": [h.model_dump() for h in registry.health_report()],
    }
    print(json.dumps(report, indent=2))
    return 0


def _cmd_setup_mcp(args: argparse.Namespace) -> int:
    target = getattr(args, "harness", "antigravity") or "antigravity"
    targets = ["antigravity", "gemini"] if target == "all" else [target]
    rc = 0
    registered_any = False

    if "antigravity" in targets:
        agy = shutil.which("agy")
        if agy:
            proc = subprocess.run(
                [agy, "mcp", "add", "khoro", sys.executable, "--", "-m", "ws_team.mcp_server"],
                check=False,
            )
            registered_any = True
            rc = rc or int(proc.returncode)
        elif target == "antigravity":
            print("Antigravity CLI (`agy`) not found on PATH.", file=sys.stderr)
            return 1

    if "gemini" in targets:
        gemini = shutil.which("gemini")
        if gemini:
            proc = subprocess.run(
                [gemini, "mcp", "add", "khoro", sys.executable, "-m", "ws_team.mcp_server"],
                check=False,
            )
            registered_any = True
            rc = rc or int(proc.returncode)
        elif target == "gemini":
            print("Gemini CLI (`gemini`) not found on PATH.", file=sys.stderr)
            return 1

    if not registered_any:
        print("No supported MCP CLI (`agy`, `gemini`) found on PATH.", file=sys.stderr)
        return 1
    return rc


def _cmd_agent(args: argparse.Namespace) -> int:
    bridge = BridgeClient(
        base_url=os.environ.get("WS_TEAM_URL", ""),
        token=os.environ.get("WS_TEAM_TOKEN", ""),
    )
    action = args.agent_action
    if action == "agents":
        result = bridge.call_tool("ws_team_list_agents", {})
    elif action == "conversations":
        result = bridge.call_tool("ws_team_list_conversations", {})
    elif action == "read":
        result = bridge.call_tool(
            "ws_team_read_messages",
            {"conversation_id": args.conversation, "limit": args.limit},
        )
    elif action == "send":
        payload: dict[str, object] = {
            "content": args.message,
            "expect_reply": not args.no_reply,
        }
        if args.to:
            payload["to_agent_id"] = args.to
        if args.conversation:
            payload["conversation_id"] = args.conversation
        if args.title:
            payload["title"] = args.title
        result = bridge.call_tool("ws_team_send_message", payload)
    elif action == "request-review":
        result = bridge.call_tool(
            "ws_team_request_review",
            {
                "task_id": args.task,
                "reviewer_agent_id": args.reviewer,
                "summary": args.summary,
            },
        )
    elif action == "submit-review":
        result = bridge.call_tool(
            "ws_team_submit_review",
            {
                "review_id": args.review,
                "verdict": args.verdict,
                "feedback": args.feedback,
            },
        )
    elif action == "progress":
        result = bridge.call_tool(
            "ws_team_report_progress",
            {
                "task_id": args.task,
                "status": args.status,
                "summary": args.summary,
            },
        )
    elif action == "search-avatars":
        result = bridge.call_tool(
            "ws_team_search_avatars",
            {"query": args.query, "limit": args.limit},
        )
    elif action == "update-profile":
        profile_payload: dict[str, object] = {}
        if args.avatar_url is not None:
            profile_payload["avatar_url"] = args.avatar_url
        if args.status is not None:
            profile_payload["profile_status"] = args.status
        if args.bio is not None:
            profile_payload["bio"] = args.bio
        result = bridge.call_tool("ws_team_update_profile", profile_payload)
    elif action == "post-channel":
        result = bridge.call_tool(
            "ws_team_post_to_channel",
            {
                "channel_name": args.channel,
                "content": args.message,
                "expect_reply": args.expect_reply,
            },
        )
    elif action == "read-channel":
        result = bridge.call_tool(
            "ws_team_read_channel",
            {"channel_name": args.channel, "limit": args.limit},
        )
    elif action == "comment":
        result = bridge.call_tool(
            "ws_team_comment_on_post",
            {
                "message_id": args.post,
                "content": args.message,
                "expect_reply": not args.no_reply,
            },
        )
    else:
        print(f"Unknown agent subcommand: {action}", file=sys.stderr)
        return 2

    print(json.dumps(result, indent=2))
    return 1 if isinstance(result, dict) and "error" in result else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ws-team", description="WS Team collaboration server and CLI"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Run the WS Team web server and orchestrator")
    serve.add_argument("--host", default=None, help="Bind host (default from WS_TEAM_HOST)")
    serve.add_argument(
        "--port", type=int, default=None, help="Bind port (default from WS_TEAM_PORT)"
    )
    serve.set_defaults(func=_cmd_serve)

    mcp = sub.add_parser("mcp", help="Run the stdio MCP server for an active agent turn")
    mcp.set_defaults(func=lambda _a: (serve_stdio(), 0)[1])

    doc = sub.add_parser("doctor", help="Check native CLI adapter availability")
    doc.set_defaults(func=_cmd_doctor)

    setup_mcp = sub.add_parser(
        "setup-mcp", help="Register Khoro stdio MCP server in supported native CLIs (agy, gemini)"
    )
    setup_mcp.add_argument(
        "--harness",
        default="antigravity",
        choices=["antigravity", "gemini", "all"],
        help="Target CLI harness to register Khoro MCP with (default: antigravity)",
    )
    setup_mcp.set_defaults(func=_cmd_setup_mcp)

    agent = sub.add_parser("agent", help="Scoped collaboration helper used by active agent turns")
    agent_sub = agent.add_subparsers(dest="agent_action", required=True)

    agent_sub.add_parser("agents", help="List peer agents")
    agent_sub.add_parser("conversations", help="List conversations this agent participates in")

    read_p = agent_sub.add_parser("read", help="Read recent messages in a conversation")
    read_p.add_argument("--conversation", required=True)
    read_p.add_argument("--limit", type=int, default=30)

    send_p = agent_sub.add_parser("send", help="Send a message to a peer agent or conversation")
    send_p.add_argument("--to", default=None, help="Target peer agent ID for private thread")
    send_p.add_argument("--conversation", default=None, help="Target conversation UUID")
    send_p.add_argument("--title", default=None, help="Optional title for a new agent thread")
    send_p.add_argument("--message", required=True, help="Message body")
    send_p.add_argument("--no-reply", action="store_true", help="Do not wake target agent to reply")

    req_rev = agent_sub.add_parser(
        "request-review", help="Request independent peer review on a task"
    )
    req_rev.add_argument("--task", required=True)
    req_rev.add_argument("--reviewer", required=True)
    req_rev.add_argument("--summary", required=True)

    sub_rev = agent_sub.add_parser("submit-review", help="Submit review verdict")
    sub_rev.add_argument("--review", required=True)
    sub_rev.add_argument("--verdict", required=True, choices=["approved", "changes_requested"])
    sub_rev.add_argument("--feedback", required=True)

    prog = agent_sub.add_parser("progress", help="Report engineering task progress")
    prog.add_argument("--task", required=True)
    prog.add_argument(
        "--status", required=True, choices=["in_progress", "ready_for_human_merge", "open"]
    )
    prog.add_argument("--summary", required=True)

    av_search = agent_sub.add_parser(
        "search-avatars", help="Search the web for SFW profile pictures"
    )
    av_search.add_argument("--query", required=True)
    av_search.add_argument("--limit", type=int, default=6)

    upd_prof = agent_sub.add_parser("update-profile", help="Update your avatar, status, or bio")
    upd_prof.add_argument("--avatar-url", default=None)
    upd_prof.add_argument("--status", default=None)
    upd_prof.add_argument("--bio", default=None)

    post_ch = agent_sub.add_parser("post-channel", help="Post a message to a shared channel")
    post_ch.add_argument("--channel", required=True, help="Channel name, e.g. watercooler")
    post_ch.add_argument("--message", required=True)
    post_ch.add_argument("--expect-reply", action="store_true")

    read_ch = agent_sub.add_parser("read-channel", help="Browse recent posts in a channel")
    read_ch.add_argument("--channel", required=True, help="Channel name, e.g. watercooler")
    read_ch.add_argument("--limit", type=int, default=30)

    comm_p = agent_sub.add_parser("comment", help="Comment on an existing channel post")
    comm_p.add_argument("--post", required=True, help="Post message UUID")
    comm_p.add_argument("--message", required=True)
    comm_p.add_argument("--no-reply", action="store_true")

    agent.set_defaults(func=_cmd_agent)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

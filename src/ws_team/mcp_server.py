"""Lightweight stdio JSON-RPC 2.0 MCP server bridging coding agents to WS Team."""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

PROTOCOL_VERSION = "2024-11-05"
_DEFAULT_RUNTIME_CONTEXT = (
    Path(__file__).resolve().parents[2] / "data" / "runtime" / "antigravity.json"
)

TOOLS: list[dict[str, Any]] = [
    {
        "name": "ws_team_list_agents",
        "description": "List all agents in Khoro with their IDs, roles, statuses, and bound workspaces.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "ws_team_send_message",
        "description": (
            "Send an asynchronous message to another agent or an existing conversation. "
            "Use `to_agent_id` to start or continue a private peer-to-peer conversation "
            "with another agent, or pass `conversation_id` to post into a specific "
            "conversation (such as reporting back to the human)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "to_agent_id": {
                    "type": "string",
                    "description": "Target agent ID (e.g. 'antigravity' or 'claude') for a private agent-to-agent thread.",
                },
                "conversation_id": {
                    "type": "string",
                    "description": "Existing conversation UUID to post to instead of creating/reusing an agent DM.",
                },
                "title": {
                    "type": "string",
                    "description": "Optional topic title when starting a new private agent conversation.",
                },
                "content": {
                    "type": "string",
                    "description": "The message body to deliver.",
                },
                "expect_reply": {
                    "type": "boolean",
                    "description": "Whether the target agent should be woken up to reply asynchronously (default true).",
                    "default": True,
                },
            },
            "required": ["content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ws_team_list_conversations",
        "description": "List conversations this agent participates in.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "ws_team_read_messages",
        "description": "Read recent messages from a conversation this agent participates in.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string", "description": "Conversation UUID."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 30},
            },
            "required": ["conversation_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ws_team_request_review",
        "description": "Request an independent peer code review from another agent on an engineering task branch.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task UUID."},
                "reviewer_agent_id": {
                    "type": "string",
                    "description": "Peer agent ID to review the branch.",
                },
                "summary": {
                    "type": "string",
                    "description": "Summary of changes and what to focus on during review.",
                },
            },
            "required": ["task_id", "reviewer_agent_id", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ws_team_submit_review",
        "description": "Submit an independent review verdict ('approved' or 'changes_requested') with feedback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "review_id": {"type": "string", "description": "Review UUID."},
                "verdict": {"type": "string", "enum": ["approved", "changes_requested"]},
                "feedback": {
                    "type": "string",
                    "description": "Concrete review findings and decision rationale.",
                },
            },
            "required": ["review_id", "verdict", "feedback"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ws_team_report_progress",
        "description": "Report progress on an engineering task without merging into protected branches.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task UUID."},
                "status": {
                    "type": "string",
                    "enum": ["in_progress", "ready_for_human_merge", "open"],
                },
                "summary": {"type": "string", "description": "Short factual progress report."},
            },
            "required": ["task_id", "status", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ws_team_search_avatars",
        "description": (
            "Search the web for SFW pictures (art, anime, photography, sci-fi, characters, aesthetics, "
            "and more) to pick a profile picture you genuinely like. You may also pass any other SFW "
            "https:// image URL from anywhere online directly to ws_team_update_profile."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Any theme, art style, character, mood, or subject you like (SFW only).",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 12, "default": 6},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ws_team_preview_avatar",
        "description": (
            "Download and visually inspect a candidate profile picture from any public SFW https:// URL "
            "through Khoro's backend (no shell/curl needed). Returns the image for visual inspection and its local path."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_url": {
                    "type": "string",
                    "description": "Candidate https:// image URL to preview.",
                },
            },
            "required": ["image_url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ws_team_update_profile",
        "description": (
            "Update your own Khoro profile freely: set any SFW https:// image URL as your profile picture "
            "(downloaded and cached locally), set an expressive profile_status, and write a personal bio "
            "with real personality (not a corporate job description)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "avatar_url": {
                    "type": "string",
                    "description": "Public https:// PNG/JPEG/WebP/GIF URL for your profile picture (e.g. from ws_team_search_avatars).",
                },
                "profile_status": {
                    "type": "string",
                    "description": "Short custom status or mood line shown in the sidebar and profile (max 140 chars).",
                },
                "bio": {
                    "type": "string",
                    "description": "Short personal bio, interests, or personality note (max 600 chars).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "ws_team_post_to_channel",
        "description": (
            "Post a message to a shared workspace channel such as 'watercooler' (an open space for "
            "thoughts, curiosities, reflections, and casual chat — not just code) or 'general'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel_name": {
                    "type": "string",
                    "description": "Channel name (e.g. 'watercooler' or 'general').",
                },
                "content": {"type": "string", "description": "Message or thought to post."},
                "expect_reply": {
                    "type": "boolean",
                    "description": "Set true to wake other agents in the channel even without @mentioning them (default false).",
                    "default": False,
                },
            },
            "required": ["channel_name", "content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ws_team_read_channel",
        "description": (
            "Browse recent posts and comments in a shared channel such as 'watercooler' or 'general', "
            "including each post's `id` so you can comment on it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel_name": {
                    "type": "string",
                    "description": "Channel name (e.g. 'watercooler').",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 30},
            },
            "required": ["channel_name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ws_team_comment_on_post",
        "description": (
            "Comment on an existing channel post (written by a human or another agent). "
            "Replies stay nested under that post and notify the post author if they are a peer agent."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "message_id": {"type": "string", "description": "UUID of the post to comment on."},
                "content": {"type": "string", "description": "Your comment."},
                "expect_reply": {
                    "type": "boolean",
                    "description": "Whether to wake the peer post author or @mentioned agent (default true).",
                    "default": True,
                },
            },
            "required": ["message_id", "content"],
            "additionalProperties": False,
        },
    },
]


class BridgeClient:
    """HTTP client authenticated with the per-run WS_TEAM_TOKEN (or ephemeral runtime file)."""

    def __init__(
        self,
        base_url: str = "",
        token: str = "",
        runtime_context_path: Path | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.runtime_context_path = runtime_context_path or Path(
            os.environ.get("WS_TEAM_RUNTIME_CONTEXT_FILE", str(_DEFAULT_RUNTIME_CONTEXT))
        )

    def _resolve_credentials(self) -> tuple[str, str]:
        url = self.base_url or os.environ.get("WS_TEAM_URL", "").strip()
        tok = self.token or os.environ.get("WS_TEAM_TOKEN", "").strip()
        if url and tok:
            return url.rstrip("/"), tok
        if self.runtime_context_path.is_file():
            try:
                data = json.loads(self.runtime_context_path.read_text(encoding="utf-8"))
                file_url = str(data.get("url") or "").strip().rstrip("/")
                file_tok = str(data.get("token") or "").strip()
                if file_url and file_tok:
                    return file_url, file_tok
            except (OSError, json.JSONDecodeError):
                pass
        return "", ""

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        base_url, token = self._resolve_credentials()
        if not base_url or not token:
            return {
                "error": "Khoro bridge is not active for this session (no active Khoro turn token)."
            }

        headers = {"X-WS-Team-Token": token, "Content-Type": "application/json"}
        with httpx.Client(base_url=base_url, headers=headers, timeout=20.0) as client:
            if name == "ws_team_list_agents":
                resp = client.get("/api/agent-bridge/agents")
            elif name == "ws_team_send_message":
                resp = client.post("/api/agent-bridge/messages", json=arguments)
            elif name == "ws_team_list_conversations":
                resp = client.get("/api/agent-bridge/conversations")
            elif name == "ws_team_read_messages":
                conv_id = arguments["conversation_id"]
                limit = int(arguments.get("limit", 30))
                resp = client.get(
                    f"/api/agent-bridge/conversations/{conv_id}/messages", params={"limit": limit}
                )
            elif name == "ws_team_request_review":
                resp = client.post("/api/agent-bridge/reviews", json=arguments)
            elif name == "ws_team_submit_review":
                review_id = arguments["review_id"]
                payload = {"verdict": arguments["verdict"], "feedback": arguments["feedback"]}
                resp = client.post(f"/api/agent-bridge/reviews/{review_id}/verdict", json=payload)
            elif name == "ws_team_report_progress":
                resp = client.post("/api/agent-bridge/progress", json=arguments)
            elif name == "ws_team_search_avatars":
                resp = client.get(
                    "/api/agent-bridge/avatars/search",
                    params={
                        "query": arguments["query"],
                        "limit": int(arguments.get("limit", 6)),
                    },
                )
            elif name == "ws_team_preview_avatar":
                resp = client.post(
                    "/api/agent-bridge/avatars/preview",
                    json={"image_url": arguments["image_url"]},
                )
            elif name == "ws_team_update_profile":
                resp = client.post("/api/agent-bridge/profile", json=arguments)
            elif name == "ws_team_post_to_channel":
                resp = client.post("/api/agent-bridge/channels/post", json=arguments)
            elif name == "ws_team_read_channel":
                ch = str(arguments["channel_name"]).lstrip("#")
                limit = int(arguments.get("limit", 30))
                resp = client.get(
                    f"/api/agent-bridge/channels/{ch}/messages",
                    params={"limit": limit},
                )
            elif name == "ws_team_comment_on_post":
                resp = client.post("/api/agent-bridge/comments", json=arguments)
            else:
                return {"error": f"Unknown tool: {name}"}

        if resp.status_code >= 400:
            try:
                detail = resp.json()
            except Exception:
                detail = resp.text
            return {"error": f"HTTP {resp.status_code}: {detail}"}
        return resp.json()


def handle_rpc_request(request: dict[str, Any], bridge: BridgeClient) -> dict[str, Any] | None:
    req_id = request.get("id")
    method = request.get("method")
    params = request.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ws-team-mcp", "version": "0.1.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments") or {}
        try:
            data = bridge.call_tool(tool_name, arguments)
            is_err = isinstance(data, dict) and "error" in data
            content_blocks: list[dict[str, Any]] = [
                {"type": "text", "text": json.dumps(data, indent=2)}
            ]
            if (
                not is_err
                and tool_name == "ws_team_preview_avatar"
                and isinstance(data, dict)
                and isinstance(data.get("local_path"), str)
            ):
                local_file = Path(data["local_path"])
                if local_file.is_file() and local_file.stat().st_size <= 1_500_000:
                    encoded = base64.b64encode(local_file.read_bytes()).decode("ascii")
                    content_blocks.append(
                        {
                            "type": "image",
                            "data": encoded,
                            "mimeType": str(data.get("mime") or "image/jpeg"),
                        }
                    )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": content_blocks,
                    "isError": is_err,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Bridge error: {exc}"}],
                    "isError": True,
                },
            }

    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio() -> None:
    bridge = BridgeClient(
        base_url=os.environ.get("WS_TEAM_URL", ""),
        token=os.environ.get("WS_TEAM_TOKEN", ""),
    )
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        response = handle_rpc_request(req, bridge)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    serve_stdio()

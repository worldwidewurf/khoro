"""Built-in native agent adapters."""

from ws_team.adapters.antigravity import AntigravityAdapter
from ws_team.adapters.base import AdapterRegistry, AgentAdapter, TurnRequest, TurnResult
from ws_team.adapters.claude_code import ClaudeCodeAdapter
from ws_team.config import Settings


def build_default_registry(settings: Settings) -> AdapterRegistry:
    registry = AdapterRegistry()
    registry.register(ClaudeCodeAdapter(settings))
    registry.register(AntigravityAdapter(settings))
    return registry


__all__ = [
    "AdapterRegistry",
    "AgentAdapter",
    "AntigravityAdapter",
    "ClaudeCodeAdapter",
    "TurnRequest",
    "TurnResult",
    "build_default_registry",
]

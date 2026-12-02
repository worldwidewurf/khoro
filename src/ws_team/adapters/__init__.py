"""Built-in native and preset coding CLI agent adapters."""

from ws_team.adapters.antigravity import AntigravityAdapter
from ws_team.adapters.base import AdapterRegistry, AgentAdapter, TurnRequest, TurnResult
from ws_team.adapters.claude_code import ClaudeCodeAdapter
from ws_team.adapters.codex import CodexAdapter
from ws_team.adapters.gemini_cli import GeminiCliAdapter
from ws_team.adapters.opencode import OpenCodeAdapter
from ws_team.adapters.presets import BUILTIN_CLI_PRESETS, CliPresetSpec, PresetCliAdapter
from ws_team.config import Settings


def build_default_registry(settings: Settings) -> AdapterRegistry:
    registry = AdapterRegistry()
    registry.register(ClaudeCodeAdapter(settings))
    registry.register(AntigravityAdapter(settings))
    registry.register(CodexAdapter(settings))
    registry.register(GeminiCliAdapter(settings))
    registry.register(OpenCodeAdapter(settings))
    for spec in BUILTIN_CLI_PRESETS:
        registry.register(PresetCliAdapter(settings, spec))
    return registry


__all__ = [
    "AdapterRegistry",
    "AgentAdapter",
    "AntigravityAdapter",
    "BUILTIN_CLI_PRESETS",
    "ClaudeCodeAdapter",
    "CliPresetSpec",
    "CodexAdapter",
    "GeminiCliAdapter",
    "OpenCodeAdapter",
    "PresetCliAdapter",
    "TurnRequest",
    "TurnResult",
    "build_default_registry",
]

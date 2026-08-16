"""Tool package exports with lazy optional tool loading."""

from src.infra.tool.registry import ToolRegistry

__all__ = [
    "ToolRegistry",
    "MCPClient",
    "audio_transcribe_tool",
    "image_generation_tool",
    "team_tool",
]


def __getattr__(name: str):
    if name == "MCPClient":
        from src.infra.tool.mcp_client import MCPClient

        return MCPClient
    if name in {"audio_transcribe_tool", "image_generation_tool", "team_tool"}:
        import importlib

        return importlib.import_module(f"src.infra.tool.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

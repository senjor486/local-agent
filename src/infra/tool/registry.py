"""Lightweight in-process tool registry."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class ToolRegistry:
    """Register callable tools or BaseTool-like objects by name."""

    def __init__(self) -> None:
        self._tools: dict[str, Callable[..., Any]] = {}
        self._tool_info: dict[str, dict[str, Any]] = {}

    def register(
        self,
        name: str,
        func: Callable[..., Any],
        description: str = "",
        parameters: dict[str, Any] | None = None,
    ) -> None:
        self._tools[name] = func
        self._tool_info[name] = {
            "name": name,
            "description": description,
            "parameters": parameters or {},
        }

    def bulk_register(self, tools: list[Any]) -> None:
        for tool in tools:
            self.register(
                name=getattr(tool, "name", tool.__class__.__name__),
                func=tool.execute,
                description=getattr(tool, "description", ""),
            )

    def unregister(self, name: str) -> bool:
        if name in self._tools:
            del self._tools[name]
            del self._tool_info[name]
            return True
        return False

    def get(self, name: str) -> Callable[..., Any] | None:
        return self._tools.get(name)

    def get_info(self, name: str) -> dict[str, Any] | None:
        return self._tool_info.get(name)

    def list_tools(self) -> list[dict[str, Any]]:
        return list(self._tool_info.values())

    def has_tool(self, name: str) -> bool:
        return name in self._tools

    async def execute(self, name: str, *args: Any, **kwargs: Any) -> Any:
        tool = self.get(name)
        if tool is None:
            raise ValueError(f"Tool '{name}' not found")

        result = tool(*args, **kwargs)
        if hasattr(result, "__await__"):
            result = await result
        return result


_global_registry = ToolRegistry()


def get_global_registry() -> ToolRegistry:
    return _global_registry


def get_tool_registry() -> ToolRegistry:
    return _global_registry


def register_tool(
    name: str,
    description: str = "",
    parameters: dict[str, Any] | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        _global_registry.register(name, func, description, parameters)
        return func

    return decorator

"""Agent registry exports."""

from __future__ import annotations

import importlib
import logging

from src.agents.core import (
    _AGENT_REGISTRY,
    AgentFactory,
    BaseGraphAgent,
    GraphBuilder,
    get_agent_class,
    get_presenter,
    list_registered_agents,
    register_agent,
)

logger = logging.getLogger(__name__)


def discover_agents() -> None:
    """Import built-in agent modules so their register_agent decorators run."""
    for module_name in (
        "src.agents.fast_agent",
        "src.agents.search_agent",
        "src.agents.team_agent",
    ):
        try:
            importlib.import_module(module_name)
        except Exception as exc:
            logger.warning("Failed to discover agent module %s: %s", module_name, exc)


async def get_agent_async(agent_id: str) -> BaseGraphAgent:
    return await AgentFactory.get(agent_id)


def list_agents(default_agent_id: str | None = None) -> list[dict]:
    return AgentFactory.list_agents(default_agent_id=default_agent_id)


__all__ = [
    "BaseGraphAgent",
    "GraphBuilder",
    "_AGENT_REGISTRY",
    "register_agent",
    "get_agent_class",
    "list_registered_agents",
    "AgentFactory",
    "get_presenter",
    "get_agent_async",
    "list_agents",
    "discover_agents",
]

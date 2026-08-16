from __future__ import annotations

import importlib


def test_all_public_agent_graphs_import() -> None:
    for module_name in (
        "src.agents.fast_agent.graph",
        "src.agents.search_agent.graph",
        "src.agents.team_agent.graph",
    ):
        assert importlib.import_module(module_name) is not None


def test_agent_runtime_exposes_stream_lifecycle() -> None:
    from src.agents.core.base import BaseGraphAgent

    assert callable(getattr(BaseGraphAgent, "stream"))
    assert callable(getattr(BaseGraphAgent, "close"))

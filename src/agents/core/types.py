from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.infra.tool.base import BaseTool


@dataclass(slots=True)
class AgentContext:
    user_id: str
    session_id: str
    run_id: str
    agent_id: str
    tools: dict[str, BaseTool] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class AgentState:
    input: str
    session_id: str
    run_id: str
    messages: list[dict[str, str]] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    output: str = ""


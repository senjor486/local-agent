from __future__ import annotations

from src.agents.core.base import BaseAgent, register_agent
from src.agents.core.types import AgentContext, AgentState
from src.agents.fast_agent.nodes import (
    build_fast_agent_context,
    fast_agent_plan,
    fast_agent_render,
)
from src.agents.fast_agent.state import FastAgentState
from src.infra.runtime.engine import RuntimeDecision, ToolResultEnvelope


@register_agent("fast")
class FastAgent(BaseAgent):
    agent_name = "Fast Agent"
    description = "【快速响应 Agent】适合直接问答、轻量任务和本地调试。"

    def _to_fast_state(self, state: AgentState) -> FastAgentState:
        return {
            "input": state.input,
            "session_id": state.session_id,
            "messages": state.messages,
            "output": state.output,
            "attachments": state.attachments,
        }

    async def plan(self, context: AgentContext, state: AgentState) -> RuntimeDecision:
        fast_context = build_fast_agent_context(context)
        fast_state = self._to_fast_state(state)
        return await fast_agent_plan(fast_context, fast_state)

    async def render(
        self,
        context: AgentContext,
        state: AgentState,
        tool_results: list[ToolResultEnvelope],
    ) -> str:
        fast_context = build_fast_agent_context(context)
        fast_state = self._to_fast_state(state)
        return await fast_agent_render(fast_context, fast_state, tool_results)

from __future__ import annotations

from src.agents.core.base import BaseAgent, register_agent
from src.agents.core.types import AgentContext, AgentState
from src.agents.search_agent.nodes import (
    build_search_agent_context,
    search_agent_plan,
    search_agent_render,
)
from src.agents.search_agent.state import SearchAgentState
from src.infra.runtime.engine import RuntimeDecision, ToolResultEnvelope


@register_agent("search")
class SearchAgent(BaseAgent):
    agent_name = "Search Agent"
    description = "【搜索型 Agent】可检索会话历史与项目概览，适合结构化分析任务。"

    def _to_search_state(self, state: AgentState) -> SearchAgentState:
        return {
            "input": state.input,
            "session_id": state.session_id,
            "messages": state.messages,
            "output": state.output,
            "attachments": state.attachments,
            "context": {},
        }

    async def plan(self, context: AgentContext, state: AgentState) -> RuntimeDecision:
        search_context = build_search_agent_context(context)
        search_state = self._to_search_state(state)
        return await search_agent_plan(search_context, search_state)

    async def render(
        self,
        context: AgentContext,
        state: AgentState,
        tool_results: list[ToolResultEnvelope],
    ) -> str:
        search_context = build_search_agent_context(context)
        search_state = self._to_search_state(state)
        return await search_agent_render(search_context, search_state, tool_results)

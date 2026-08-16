from __future__ import annotations

import asyncio
from dataclasses import asdict
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator

from src.agents.core.types import AgentContext, AgentState
from src.infra.tool.base import ToolResult
from src.kernel.config import settings
from src.writer.presenter import EventPresenter


@dataclass(slots=True)
class ToolInvocationPlan:
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    reason: str = ""


@dataclass(slots=True)
class RuntimeDecision:
    summary: str
    tool_invocations: list[ToolInvocationPlan] = field(default_factory=list)


@dataclass(slots=True)
class ToolResultEnvelope:
    name: str
    content: str
    metadata: dict[str, Any] = field(default_factory=dict)


class AgentRuntimeEngine:
    def __init__(self, presenter: EventPresenter) -> None:
        self.presenter = presenter

    def _checkpoint_store(self, context: AgentContext) -> Any | None:
        return context.metadata.get("checkpoint_store")

    def _snapshot_state(
        self,
        *,
        context: AgentContext,
        state: AgentState,
        decision: RuntimeDecision | None = None,
        tool_results: list[ToolResultEnvelope] | None = None,
    ) -> dict[str, Any]:
        snapshot = {
            "context": {
                "user_id": context.user_id,
                "session_id": context.session_id,
                "run_id": context.run_id,
                "agent_id": context.agent_id,
                "metadata": {
                    key: value
                    for key, value in context.metadata.items()
                    if key != "checkpoint_store"
                },
                "tool_names": sorted(context.tools),
            },
            "state": {
                "input": state.input,
                "session_id": state.session_id,
                "run_id": state.run_id,
                "messages": list(state.messages),
                "attachments": list(state.attachments),
                "output": state.output,
            },
        }
        if decision is not None:
            snapshot["decision"] = {
                "summary": decision.summary,
                "tool_invocations": [asdict(item) for item in decision.tool_invocations],
            }
        if tool_results is not None:
            snapshot["tool_results"] = [asdict(item) for item in tool_results]
        return snapshot

    async def _save_checkpoint(
        self,
        context: AgentContext,
        state: AgentState,
        *,
        decision: RuntimeDecision | None = None,
        tool_results: list[ToolResultEnvelope] | None = None,
        action: str,
    ) -> dict[str, Any] | None:
        store = self._checkpoint_store(context)
        if store is None:
            return None
        snapshot = self._snapshot_state(
            context=context,
            state=state,
            decision=decision,
            tool_results=tool_results,
        )
        try:
            store.save(
                session_id=context.session_id,
                agent_id=context.agent_id,
                run_id=context.run_id,
                state=snapshot,
            )
            return self.presenter.checkpoint(action, snapshot)
        except Exception:
            return None

    async def run(self, agent, context: AgentContext, state: AgentState) -> AsyncGenerator[dict, None]:
        yield self.presenter.agent_start(agent.agent_id, agent.agent_name)
        checkpoint_event = await self._save_checkpoint(context, state, action="start")
        if checkpoint_event is not None:
            yield checkpoint_event

        decision = await agent.plan(context, state)
        yield self.presenter.run_status("planning", decision.summary)
        checkpoint_event = await self._save_checkpoint(context, state, decision=decision, action="planned")
        if checkpoint_event is not None:
            yield checkpoint_event

        tool_results: list[ToolResultEnvelope] = []
        for call in decision.tool_invocations:
            tool = context.tools.get(call.name)
            if tool is None:
                yield self.presenter.tool_error(call.name, "Tool is not registered.")
                continue

            yield self.presenter.tool_start(call.name, call.args, call.reason)
            try:
                result: ToolResult = await tool.execute(context, call.args)
            except Exception as exc:  # pragma: no cover - defensive runtime path
                yield self.presenter.tool_error(call.name, str(exc))
                continue

            tool_results.append(
                ToolResultEnvelope(
                    name=result.name,
                    content=result.content,
                    metadata=result.metadata,
                )
            )
            yield self.presenter.tool_end(call.name, result.content, result.metadata)
            checkpoint_event = await self._save_checkpoint(
                context,
                state,
                decision=decision,
                tool_results=tool_results,
                action=f"tool:{call.name}",
            )
            if checkpoint_event is not None:
                yield checkpoint_event

        response = await agent.render(context, state, tool_results)
        state.output = response
        checkpoint_event = await self._save_checkpoint(
            context,
            state,
            decision=decision,
            tool_results=tool_results,
            action="rendered",
        )
        if checkpoint_event is not None:
            yield checkpoint_event

        yield self.presenter.message_start("assistant")
        for chunk in self._chunk_text(response):
            yield self.presenter.message_delta(chunk)
            await asyncio.sleep(settings.STREAM_DELAY_SECONDS)

        yield self.presenter.agent_end(agent.agent_id)
        yield self.presenter.run_done()

    def _chunk_text(self, text: str) -> list[str]:
        size = max(settings.STREAM_CHUNK_SIZE, 1)
        return [text[i : i + size] for i in range(0, len(text), size)] or [""]

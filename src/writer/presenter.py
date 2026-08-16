from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class EventPresenter:
    session_id: str
    run_id: str
    agent_id: str
    _counter: int = 0

    def _event(self, name: str, data: dict[str, Any]) -> dict[str, Any]:
        self._counter += 1
        return {
            "id": str(self._counter),
            "event": name,
            "data": data,
        }

    def run_created(self) -> dict[str, Any]:
        return self._event(
            "run:created",
            {
                "session_id": self.session_id,
                "run_id": self.run_id,
                "agent_id": self.agent_id,
            },
        )

    def agent_start(self, agent_id: str, agent_name: str) -> dict[str, Any]:
        return self._event(
            "agent:start",
            {
                "agent_id": agent_id,
                "agent_name": agent_name,
            },
        )

    def agent_end(self, agent_id: str, status: str = "completed") -> dict[str, Any]:
        return self._event(
            "agent:end",
            {
                "agent_id": agent_id,
                "status": status,
            },
        )

    def run_status(self, status: str, message: str) -> dict[str, Any]:
        return self._event(
            "run:status",
            {
                "status": status,
                "message": message,
            },
        )

    def checkpoint(self, action: str, state: dict[str, Any]) -> dict[str, Any]:
        return self._event(
            "checkpoint",
            {
                "action": action,
                "state": state,
            },
        )

    def message_start(self, role: str) -> dict[str, Any]:
        return self._event("message:start", {"role": role})

    def message_delta(self, delta: str) -> dict[str, Any]:
        return self._event("message:delta", {"delta": delta})

    def tool_start(self, name: str, args: dict[str, Any], reason: str) -> dict[str, Any]:
        return self._event(
            "tool:start",
            {
                "name": name,
                "args": args,
                "reason": reason,
            },
        )

    def tool_end(self, name: str, content: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._event(
            "tool:end",
            {
                "name": name,
                "content": content,
                "metadata": metadata or {},
            },
        )

    def tool_error(self, name: str, message: str) -> dict[str, Any]:
        return self._event(
            "tool:error",
            {
                "name": name,
                "message": message,
            },
        )

    def run_error(self, message: str) -> dict[str, Any]:
        return self._event("run:error", {"message": message})

    def run_done(self, status: str = "completed") -> dict[str, Any]:
        return self._event("run:done", {"status": status})

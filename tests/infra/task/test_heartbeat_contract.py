from __future__ import annotations

import pytest

from src.infra.task import heartbeat as heartbeat_module


class _FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set(self, key, value, ex=None):
        self.values[key] = str(value)

    async def get(self, key):
        return self.values.get(key)

    async def delete(self, key):
        self.values.pop(key, None)


@pytest.mark.asyncio
async def test_heartbeat_writes_and_removes_run_key(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRedis()
    monkeypatch.setattr(heartbeat_module, "get_redis_client", lambda: fake)
    heartbeat = heartbeat_module.TaskHeartbeat()
    await heartbeat.start("run-1")
    await heartbeat.stop("run-1")
    assert "run-1" not in heartbeat._heartbeat_tasks
    assert await heartbeat.check_exists("run-1") is False

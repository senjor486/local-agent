from __future__ import annotations

import asyncio
import json
import time

import pytest

from src.infra.task.tool_ledger import ToolExecutionLedger


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, tuple[str, float | None]] = {}

    def _get_live(self, key: str) -> str | None:
        item = self.values.get(key)
        if item is None:
            return None
        value, expires_at = item
        if expires_at is not None and expires_at <= time.monotonic():
            self.values.pop(key, None)
            return None
        return value

    async def get(self, key: str) -> str | None:
        return self._get_live(key)

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if nx and self._get_live(key) is not None:
            return False
        expires_at = time.monotonic() + ex if ex else None
        self.values[key] = (value, expires_at)
        return True

    async def expire(self, key: str, ttl: int) -> bool:
        value = self._get_live(key)
        if value is None:
            return False
        self.values[key] = (value, time.monotonic() + ttl)
        return True

    async def eval(self, script: str, numkeys: int, key: str, *args: str) -> int:
        current = self._get_live(key)
        if current is None:
            return 0
        payload = json.loads(current)
        owner = args[0]
        if payload.get("owner") != owner:
            return 0
        payload.update(json.loads(args[1]))
        self.values[key] = (json.dumps(payload), time.monotonic() + int(args[2]))
        return 1


@pytest.mark.asyncio
async def test_first_acquire_and_success_are_reused_without_reexecution() -> None:
    redis = FakeRedis()
    ledger = ToolExecutionLedger(redis_client=redis, lease_ttl_seconds=30)

    first = await ledger.acquire("session-1", "call-1", "write_file", {"path": "a"}, "run-1")
    assert first.acquired is True
    assert first.record.status == "started"

    await ledger.mark_succeeded(first.record, "written")
    second = await ledger.acquire("session-1", "call-1", "write_file", {"path": "a"}, "run-2")

    assert second.acquired is False
    assert second.replay is True
    assert second.record.status == "succeeded"
    assert second.record.result == "written"


@pytest.mark.asyncio
async def test_active_started_lease_blocks_other_worker_and_expiry_allows_takeover() -> None:
    redis = FakeRedis()
    ledger = ToolExecutionLedger(redis_client=redis, lease_ttl_seconds=1)

    first = await ledger.acquire("session-1", "call-2", "send_email", {"to": "a"}, "run-1")
    blocked = await ledger.acquire("session-1", "call-2", "send_email", {"to": "a"}, "run-2")
    assert first.acquired is True
    assert blocked.acquired is False
    assert blocked.busy is True

    await asyncio.sleep(1.05)
    takeover = await ledger.acquire("session-1", "call-2", "send_email", {"to": "a"}, "run-2")
    assert takeover.acquired is True
    assert takeover.record.run_id == "run-2"


@pytest.mark.asyncio
async def test_argument_hash_mismatch_is_not_replayed() -> None:
    redis = FakeRedis()
    ledger = ToolExecutionLedger(redis_client=redis, lease_ttl_seconds=30)

    first = await ledger.acquire("session-1", "call-3", "write_file", {"path": "a"}, "run-1")
    await ledger.mark_failed(first.record, "permission denied")
    conflict = await ledger.acquire("session-1", "call-3", "write_file", {"path": "b"}, "run-2")

    assert conflict.acquired is False
    assert conflict.conflict is True
    assert conflict.record.error == "permission denied"

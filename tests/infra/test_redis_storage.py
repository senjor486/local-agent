from __future__ import annotations

import pytest

from src.infra.storage.redis import RedisStorage


class _FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}

    async def set(self, key, value, ex=None):
        self.values[key] = str(value)
        return True

    async def get(self, key):
        return self.values.get(key)

    async def delete(self, key):
        return int(self.values.pop(key, None) is not None)

    async def xadd(self, key, fields, maxlen=None):
        entries = self.streams.setdefault(key, [])
        entry_id = f"0-\n{len(entries) + 1}"
        entries.append((entry_id, fields))
        return entry_id

    async def xrange(self, key, min="-", max="+", count=None):
        entries = self.streams.get(key, [])
        return entries[:count] if count else entries


@pytest.mark.asyncio
async def test_redis_storage_round_trips_json_and_deletes() -> None:
    storage = RedisStorage()
    fake = _FakeRedis()
    storage._client = fake

    await storage.set("state", {"status": "running"}, ttl=30)
    assert await storage.get("state") == {"status": "running"}
    assert await storage.delete("state") is True
    assert await storage.get("state") is None


@pytest.mark.asyncio
async def test_redis_storage_stream_serializes_and_parses_fields() -> None:
    storage = RedisStorage()
    fake = _FakeRedis()
    storage._client = fake

    await storage.xadd("events", {"event_type": "tool:start", "data": {"name": "ls"}})
    entries = await storage.xrange("events")
    assert entries[0][1]["event_type"] == "tool:start"
    assert entries[0][1]["data"] == {"name": "ls"}

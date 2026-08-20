from __future__ import annotations

import pytest

from src.infra.rate_limit import RedisFixedWindowLimiter


class FakeRedis:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def eval(self, _script: str, _keys: int, key: str, _window: int) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]


@pytest.mark.asyncio
async def test_fixed_window_limiter_rejects_after_limit(monkeypatch) -> None:
    redis = FakeRedis()
    monkeypatch.setattr("src.infra.rate_limit.get_redis_client", lambda: redis)
    limiter = RedisFixedWindowLimiter()

    assert (await limiter.check("chat:user:u1", limit=2, window_seconds=60)).allowed
    assert (await limiter.check("chat:user:u1", limit=2, window_seconds=60)).allowed
    result = await limiter.check("chat:user:u1", limit=2, window_seconds=60)

    assert result.allowed is False
    assert result.count == 3
    assert result.limit == 2
    assert result.retry_after >= 1

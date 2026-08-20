"""Small Redis-backed fixed-window rate limiter for public API entry points."""

from __future__ import annotations

import time
from dataclasses import dataclass

from src.infra.storage.redis import get_redis_client


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    count: int
    limit: int
    retry_after: int


class RedisFixedWindowLimiter:
    """Atomic fixed-window limiter shared by all API instances."""

    _SCRIPT = """
    local count = redis.call('incr', KEYS[1])
    if count == 1 then redis.call('expire', KEYS[1], ARGV[1]) end
    return count
    """

    def __init__(self) -> None:
        self._redis = get_redis_client()

    async def check(self, key: str, *, limit: int, window_seconds: int) -> RateLimitResult:
        limit = max(1, int(limit))
        window_seconds = max(1, int(window_seconds))
        bucket = int(time.time() // window_seconds)
        redis_key = f"ratelimit:{key}:{bucket}"
        count = int(await self._redis.eval(self._SCRIPT, 1, redis_key, window_seconds))
        remaining = window_seconds - int(time.time() % window_seconds)
        return RateLimitResult(count <= limit, count, limit, max(1, remaining))

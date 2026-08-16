from __future__ import annotations

from src.kernel.config import settings


def test_runtime_configuration_exposes_redis_and_mongodb_dependencies() -> None:
    assert settings.REDIS_URL
    assert settings.MONGODB_URL

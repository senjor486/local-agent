"""
Storage package exports.

Heavy backends are loaded lazily. The local runtime now uses MongoDB for
users, sessions, runs, messages, settings, and run events.
"""

from src.infra.storage.base import StorageBase

__all__ = [
    "StorageBase",
    "MongoDBStorage",
    "RedisStorage",
    "get_connection_pool",
    "create_postgres_store",
    "close_connection_pool",
]


def __getattr__(name: str):
    if name == "MongoDBStorage":
        from src.infra.storage.mongodb import MongoDBStorage

        return MongoDBStorage
    if name == "RedisStorage":
        from src.infra.storage.redis import RedisStorage

        return RedisStorage
    if name in {"get_connection_pool", "create_postgres_store", "close_connection_pool"}:
        from src.infra.storage import postgres

        return getattr(postgres, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

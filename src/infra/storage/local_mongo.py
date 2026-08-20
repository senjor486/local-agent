from __future__ import annotations

from functools import lru_cache
from typing import Any
from urllib.parse import quote_plus

from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.collection import Collection
from pymongo.database import Database

from src.kernel.config import settings


class LocalMongoStore:
    """Synchronous MongoDB adapter for the local FastAPI runtime."""

    def __init__(self) -> None:
        self._client: MongoClient[Any] | None = None
        self._db: Database[Any] | None = None
        self._initialized = False

    @property
    def client(self) -> MongoClient[Any]:
        if self._client is None:
            self._client = MongoClient(
                _connection_string(),
                minPoolSize=max(0, int(getattr(settings, "MONGODB_POOL_MIN_SIZE", 2))),
                maxPoolSize=max(1, int(getattr(settings, "MONGODB_POOL_MAX_SIZE", 20))),
                serverSelectionTimeoutMS=5000,
                connectTimeoutMS=5000,
                uuidRepresentation="standard",
            )
        return self._client

    @property
    def db(self) -> Database[Any]:
        if self._db is None:
            self._db = self.client[settings.MONGODB_DB]
        return self._db

    def collection(self, name: str) -> Collection[Any]:
        return self.db[name]

    def initialize(self) -> None:
        if self._initialized:
            return
        self.client.admin.command("ping")
        self.collection("local_users").create_index("username", unique=True)
        self.collection("local_sessions").create_index([("user_id", ASCENDING), ("updated_at", DESCENDING)])
        self.collection("local_runs").create_index([("session_id", ASCENDING), ("created_at", ASCENDING)])
        self.collection("local_messages").create_index([("session_id", ASCENDING), ("created_at", ASCENDING)])
        self.collection("local_run_events").create_index([("run_id", ASCENDING), ("created_at", ASCENDING)])
        self.collection("local_user_settings").create_index("user_id", unique=True)
        self.collection("local_artifacts").create_index([("user_id", ASCENDING), ("created_at", DESCENDING)])
        self.collection("local_artifacts").create_index([("session_id", ASCENDING), ("created_at", DESCENDING)])
        self._initialized = True

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
        self._client = None
        self._db = None
        self._initialized = False


def _connection_string() -> str:
    base_url = settings.MONGODB_URL
    username = settings.MONGODB_USERNAME
    password = settings.MONGODB_PASSWORD
    auth_source = settings.MONGODB_AUTH_SOURCE
    if not username or not password:
        return base_url
    encoded_user = quote_plus(username)
    encoded_pass = quote_plus(password)
    if base_url.startswith("mongodb://"):
        rest = base_url[len("mongodb://") :]
        return f"mongodb://{encoded_user}:{encoded_pass}@{rest}?authSource={auth_source}"
    if base_url.startswith("mongodb+srv://"):
        rest = base_url[len("mongodb+srv://") :]
        return f"mongodb+srv://{encoded_user}:{encoded_pass}@{rest}?authSource={auth_source}"
    return base_url


@lru_cache
def get_local_mongo_store() -> LocalMongoStore:
    return LocalMongoStore()

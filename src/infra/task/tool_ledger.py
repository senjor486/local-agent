from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any


_UPDATE_SCRIPT = """
local current = redis.call('get', KEYS[1])
if not current then return 0 end
local payload = cjson.decode(current)
if payload['owner'] ~= ARGV[1] then return 0 end
local updates = cjson.decode(ARGV[2])
for key, value in pairs(updates) do payload[key] = value end
redis.call('set', KEYS[1], cjson.encode(payload), 'EX', ARGV[3])
return 1
"""


@dataclass(frozen=True)
class ToolLedgerRecord:
    session_id: str
    tool_call_id: str
    tool_name: str
    arguments_hash: str
    status: str
    run_id: str
    owner: str
    result: str | None = None
    error: str | None = None
    updated_at: float = 0.0

    @classmethod
    def from_json(cls, raw: str) -> "ToolLedgerRecord":
        return cls(**json.loads(raw))

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class ToolLedgerAcquire:
    record: ToolLedgerRecord
    acquired: bool
    replay: bool = False
    busy: bool = False
    conflict: bool = False


class ToolExecutionLedger:
    """Redis-backed execution ledger for recovery-safe tool calls."""

    key_prefix = "agent:tool"

    def __init__(
        self,
        *,
        redis_client: Any,
        lease_ttl_seconds: int = 120,
        result_ttl_seconds: int = 86400,
    ) -> None:
        self.redis = redis_client
        self.lease_ttl_seconds = max(1, int(lease_ttl_seconds))
        self.result_ttl_seconds = max(self.lease_ttl_seconds, int(result_ttl_seconds))

    @classmethod
    def from_shared_client(cls, *, lease_ttl_seconds: int = 120) -> "ToolExecutionLedger":
        from src.infra.storage.redis import get_redis_client
        from src.kernel.config import settings

        return cls(
            redis_client=get_redis_client(),
            lease_ttl_seconds=int(
                getattr(settings, "TOOL_EXECUTION_LEASE_TTL_SECONDS", lease_ttl_seconds)
            ),
            result_ttl_seconds=int(
                getattr(settings, "TOOL_EXECUTION_RESULT_TTL_SECONDS", 86400)
            ),
        )

    @classmethod
    def key_for(cls, session_id: str, tool_call_id: str) -> str:
        return f"{cls.key_prefix}:{session_id}:{tool_call_id}"

    @staticmethod
    def arguments_hash(arguments: dict[str, Any]) -> str:
        canonical = json.dumps(arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    async def acquire(
        self,
        session_id: str,
        tool_call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        run_id: str,
    ) -> ToolLedgerAcquire:
        key = self.key_for(session_id, tool_call_id)
        argument_hash = self.arguments_hash(arguments)
        record = ToolLedgerRecord(
            session_id=session_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            arguments_hash=argument_hash,
            status="started",
            run_id=run_id,
            owner=uuid.uuid4().hex,
            updated_at=time.time(),
        )
        if await self.redis.set(key, record.to_json(), ex=self.lease_ttl_seconds, nx=True):
            return ToolLedgerAcquire(record=record, acquired=True)

        raw = await self.redis.get(key)
        if raw is None:
            if await self.redis.set(key, record.to_json(), ex=self.lease_ttl_seconds, nx=True):
                return ToolLedgerAcquire(record=record, acquired=True)
            raw = await self.redis.get(key)
        if raw is None:
            return ToolLedgerAcquire(record=record, acquired=False, busy=True)

        existing = ToolLedgerRecord.from_json(raw)
        if existing.tool_name != tool_name or existing.arguments_hash != argument_hash:
            return ToolLedgerAcquire(record=existing, acquired=False, conflict=True)
        if existing.status in {"succeeded", "failed"}:
            return ToolLedgerAcquire(record=existing, acquired=False, replay=True)
        return ToolLedgerAcquire(record=existing, acquired=False, busy=True)

    async def mark_succeeded(self, record: ToolLedgerRecord, result: str) -> ToolLedgerRecord:
        return await self._mark(record, {"status": "succeeded", "result": result, "error": None})

    async def mark_failed(
        self,
        record: ToolLedgerRecord,
        error: str,
        *,
        result: str | None = None,
    ) -> ToolLedgerRecord:
        return await self._mark(record, {"status": "failed", "error": error, "result": result})

    async def _mark(self, record: ToolLedgerRecord, updates: dict[str, Any]) -> ToolLedgerRecord:
        updated = {**updates, "updated_at": time.time()}
        key = self.key_for(record.session_id, record.tool_call_id)
        try:
            changed = await self.redis.eval(
                _UPDATE_SCRIPT,
                1,
                key,
                record.owner,
                json.dumps(updated, ensure_ascii=False, separators=(",", ":")),
                str(self.result_ttl_seconds),
            )
        except (AttributeError, NotImplementedError):
            current = await self.redis.get(key)
            changed = 0
            if current:
                existing = ToolLedgerRecord.from_json(current)
                if existing.owner == record.owner:
                    payload = {**existing.__dict__, **updated}
                    await self.redis.set(key, json.dumps(payload, ensure_ascii=False), ex=self.result_ttl_seconds)
                    changed = 1
        if not changed:
            current = await self.redis.get(key)
            return ToolLedgerRecord.from_json(current) if current else record
        current = await self.redis.get(key)
        return ToolLedgerRecord.from_json(current) if current else record

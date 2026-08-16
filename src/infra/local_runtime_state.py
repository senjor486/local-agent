from __future__ import annotations

import asyncio
from typing import Any

from src.infra.utils.datetime import utc_now
from src.kernel.config import settings


MONGO_RUNTIME_TIMEOUT_SECONDS = 1.5


async def save_runtime_checkpoint(
    *,
    session_id: str,
    run_id: str,
    agent_id: str,
    action: str,
    state: dict[str, Any],
) -> bool:
    """Persist a lightweight run checkpoint to MongoDB for the local task path."""
    if str(settings.CHECKPOINT_BACKEND).lower() not in {"mongodb", "mongo"}:
        return False
    try:
        from src.infra.storage.mongodb import get_mongo_client

        client = get_mongo_client()
        await asyncio.wait_for(
            client[settings.MONGODB_DB]["local_run_checkpoints"].insert_one(
                {
                    "session_id": session_id,
                    "run_id": run_id,
                    "agent_id": agent_id,
                    "action": action,
                    "state": state,
                    "created_at": utc_now(),
                }
            ),
            timeout=MONGO_RUNTIME_TIMEOUT_SECONDS,
        )
        return True
    except Exception:
        return False


async def save_runtime_store(
    *,
    session_id: str,
    run_id: str,
    agent_id: str,
    key: str,
    value: dict[str, Any],
) -> bool:
    """Persist run-level facts to MongoDB store so fallback runs still use Mongo."""
    try:
        from src.infra.storage.mongodb import get_mongo_client

        client = get_mongo_client()
        await asyncio.wait_for(
            client[settings.MONGODB_DB]["local_run_store"].update_one(
                {"session_id": session_id, "run_id": run_id, "key": key},
                {
                    "$set": {
                        "session_id": session_id,
                        "run_id": run_id,
                        "agent_id": agent_id,
                        "key": key,
                        "value": value,
                        "updated_at": utc_now(),
                    },
                    "$setOnInsert": {"created_at": utc_now()},
                },
                upsert=True,
            ),
            timeout=MONGO_RUNTIME_TIMEOUT_SECONDS,
        )
        return True
    except Exception:
        return False


async def load_runtime_recovery_context(
    *,
    session_id: str,
    source_run_id: str,
) -> dict[str, Any]:
    """Load lightweight checkpoint/store facts for a recovery run."""
    context: dict[str, Any] = {
        "source_run_id": source_run_id,
        "checkpoints": [],
        "store": [],
        "latest_checkpoint": None,
    }
    try:
        from src.infra.storage.mongodb import get_mongo_client

        client = get_mongo_client()
        db = client[settings.MONGODB_DB]
        checkpoints = (
            await db["local_run_checkpoints"]
            .find({"session_id": session_id, "run_id": source_run_id})
            .sort("created_at", -1)
            .limit(8)
            .to_list(length=8)
        )
        checkpoint_items = []
        for item in reversed(checkpoints):
            checkpoint_items.append(
                {
                    "action": item.get("action"),
                    "state": item.get("state") or {},
                    "created_at": str(item.get("created_at")),
                }
            )
        context["checkpoints"] = checkpoint_items
        context["latest_checkpoint"] = checkpoint_items[-1] if checkpoint_items else None

        store_items = (
            await db["local_run_store"]
            .find({"session_id": session_id, "run_id": source_run_id})
            .sort("updated_at", -1)
            .limit(20)
            .to_list(length=20)
        )
        context["store"] = [
            {
                "key": item.get("key"),
                "value": item.get("value") or {},
                "updated_at": str(item.get("updated_at")),
            }
            for item in store_items
        ]
    except Exception as exc:
        context["error"] = f"{type(exc).__name__}: {exc}"
    return context


async def get_runtime_mongo_diagnostics(
    session_id: str,
    run_id: str,
    user_id: str | None = None,
) -> dict[str, Any]:
    diagnostics = {
        "connected": False,
        "local_checkpoint_count": 0,
        "local_store_count": 0,
        "langgraph_checkpoint_count": 0,
        "langgraph_store_count": 0,
        "memory": {
            "status": "disabled" if not settings.ENABLE_MEMORY else "unavailable",
            "backend": "native" if settings.ENABLE_MEMORY else "none",
            "stored_count": 0,
            "by_type": {},
            "by_source": {},
            "auto_count": 0,
            "manual_count": 0,
            "embedding": bool(
                getattr(settings, "NATIVE_MEMORY_EMBEDDING_API_BASE", "")
                and getattr(settings, "NATIVE_MEMORY_EMBEDDING_API_KEY", "")
            ),
            "index_enabled": bool(getattr(settings, "NATIVE_MEMORY_INDEX_ENABLED", True)),
            "compaction": {
                "enabled": bool(getattr(settings, "NATIVE_MEMORY_AUTO_COMPACT_ENABLED", True)),
                "threshold": int(getattr(settings, "NATIVE_MEMORY_AUTO_COMPACT_THRESHOLD", 40)),
            },
            "notes": [],
        },
    }
    try:
        from src.infra.storage.mongodb import get_mongo_client

        client = get_mongo_client()
        db = client[settings.MONGODB_DB]
        await asyncio.wait_for(
            client.admin.command("ping"),
            timeout=MONGO_RUNTIME_TIMEOUT_SECONDS,
        )
        diagnostics["connected"] = True
        diagnostics["local_checkpoint_count"] = await db["local_run_checkpoints"].count_documents(
            {"run_id": run_id}
        )
        diagnostics["local_store_count"] = await db["local_run_store"].count_documents(
            {"run_id": run_id}
        )
        diagnostics["langgraph_checkpoint_count"] = await db["checkpoints"].count_documents(
            {
                "$or": [
                    {"thread_id": session_id},
                    {"configurable.thread_id": session_id},
                    {"metadata.thread_id": session_id},
                ]
            }
        )
        diagnostics["langgraph_store_count"] = await db["store"].count_documents(
            {"namespace": {"$in": [session_id, f"assistant-{session_id}"]}}
        )
        if settings.ENABLE_MEMORY and user_id:
            memory_collection = db["native_memories"]
            memory_query = {"user_id": user_id, "source": {"$ne": "session_summary"}}
            diagnostics["memory"]["stored_count"] = await memory_collection.count_documents(
                memory_query
            )
            type_rows = await memory_collection.aggregate(
                [
                    {"$match": memory_query},
                    {"$group": {"_id": "$memory_type", "count": {"$sum": 1}}},
                ]
            ).to_list(length=20)
            source_rows = await memory_collection.aggregate(
                [
                    {"$match": memory_query},
                    {"$group": {"_id": "$source", "count": {"$sum": 1}}},
                ]
            ).to_list(length=20)
            diagnostics["memory"]["by_type"] = {
                str(row.get("_id") or "unknown"): int(row.get("count") or 0)
                for row in type_rows
            }
            diagnostics["memory"]["by_source"] = {
                str(row.get("_id") or "unknown"): int(row.get("count") or 0)
                for row in source_rows
            }
            diagnostics["memory"]["auto_count"] = int(
                diagnostics["memory"]["by_source"].get("auto_retained", 0)
            )
            diagnostics["memory"]["manual_count"] = int(
                diagnostics["memory"]["by_source"].get("manual", 0)
            )
            diagnostics["memory"]["status"] = "ready"
            if not diagnostics["memory"]["stored_count"]:
                diagnostics["memory"]["notes"].append("no memories stored for this user")
    except Exception as exc:
        diagnostics["error"] = f"{type(exc).__name__}: {exc}"
        diagnostics["memory"]["status"] = "error"
        diagnostics["memory"]["notes"].append(diagnostics["error"])
    return diagnostics

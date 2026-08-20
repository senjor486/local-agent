from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

from src.infra.session.models import (
    MessageRecord,
    RunEventRecord,
    RunRecord,
    SessionDetail,
    SessionRecord,
)
from src.infra.storage.local_mongo import get_local_mongo_store


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _strip_mongo_id(doc: dict | None) -> dict | None:
    if not doc:
        return None
    doc = dict(doc)
    doc.pop("_id", None)
    return doc


class SessionService:
    def __init__(self) -> None:
        self.store = get_local_mongo_store()

    @property
    def sessions(self):
        return self.store.collection("local_sessions")

    @property
    def runs(self):
        return self.store.collection("local_runs")

    @property
    def messages(self):
        return self.store.collection("local_messages")

    @property
    def run_events(self):
        return self.store.collection("local_run_events")

    def initialize(self) -> None:
        self.store.initialize()

    def reconcile_interrupted_active_runs(self) -> int:
        """Mark non-terminal local runs from a previous process as failed.

        The local task runner keeps asyncio tasks in process memory. After a
        restart those tasks cannot still be running, so Mongo must be reconciled
        or historical sessions will stay stuck in pending/running forever.
        """
        now = _utc_now()
        active_statuses = ["pending", "running", "cancelling"]
        rows = list(self.runs.find({"status": {"$in": active_statuses}}))
        reconciled = 0
        for row in rows:
            run_id = str(row.get("id") or "")
            session_id = str(row.get("session_id") or "")
            if not run_id or not session_id:
                continue
            old_status = str(row.get("status") or "unknown")
            error = f"Run interrupted by server restart while status was {old_status}."
            terminal_status = "cancelled" if old_status == "cancelling" else "failed"
            self.runs.update_one(
                {"id": run_id, "status": {"$in": active_statuses}},
                {
                    "$set": {
                        "status": terminal_status,
                        "error": error,
                        "updated_at": now,
                        "metadata.recoverable": True,
                        "metadata.error_code": "server_restart",
                        "metadata.interrupted_status": old_status,
                    }
                },
            )
            self.sessions.update_one(
                {"id": session_id, "metadata.current_run_id": run_id},
                {
                    "$set": {
                        "metadata.task_status": terminal_status,
                        "metadata.task_recoverable": True,
                        "metadata.interrupted_run_id": run_id,
                        "metadata.task_error": error,
                        "metadata.task_error_code": "server_restart",
                        "updated_at": now,
                    }
                },
            )
            self.add_run_event(
                session_id=session_id,
                run_id=run_id,
                event_type="task:interrupted",
                data={
                    "status": terminal_status,
                    "previous_status": old_status,
                    "run_id": run_id,
                    "session_id": session_id,
                    "reason": "server_restart",
                    "message": error,
                },
            )
            reconciled += 1
        return reconciled

    def create_session(
        self,
        *,
        user_id: str,
        agent_id: str,
        title: str,
        metadata: dict | None = None,
    ) -> SessionRecord:
        now = _utc_now()
        session = SessionRecord(
            id=uuid4().hex,
            user_id=user_id,
            agent_id=agent_id,
            title=title,
            created_at=now,
            updated_at=now,
            metadata=metadata or {},
        )
        self.sessions.insert_one({**session.model_dump(), "_id": session.id})
        return session

    def touch_session(self, session_id: str) -> None:
        self.sessions.update_one({"id": session_id}, {"$set": {"updated_at": _utc_now()}})

    def update_session_title(self, session_id: str, title: str) -> None:
        self.sessions.update_one(
            {"id": session_id},
            {"$set": {"title": title, "updated_at": _utc_now()}},
        )

    def update_session_metadata(self, session_id: str, metadata: dict) -> None:
        self.sessions.update_one(
            {"id": session_id},
            {"$set": {"metadata": metadata, "updated_at": _utc_now()}},
        )

    def merge_session_metadata(self, session_id: str, metadata: dict) -> None:
        if not metadata:
            return
        self.sessions.update_one(
            {"id": session_id},
            {
                "$set": {
                    **{f"metadata.{key}": value for key, value in metadata.items()},
                    "updated_at": _utc_now(),
                }
            },
        )

    def get_session(self, session_id: str) -> SessionRecord | None:
        row = _strip_mongo_id(self.sessions.find_one({"id": session_id}))
        return SessionRecord(**row) if row else None

    def delete_session(self, session_id: str, *, user_id: str) -> bool:
        session = self.get_session(session_id)
        if session is None or session.user_id != user_id:
            return False
        self.run_events.delete_many({"session_id": session_id})
        self.messages.delete_many({"session_id": session_id})
        self.runs.delete_many({"session_id": session_id})
        result = self.sessions.delete_one({"id": session_id, "user_id": user_id})
        return result.deleted_count > 0

    def list_sessions(self, *, user_id: str | None = None, limit: int = 50) -> list[SessionRecord]:
        query = {"user_id": user_id} if user_id else {}
        cursor = self.sessions.find(query).sort("updated_at", -1).limit(max(1, min(limit, 200)))
        return [SessionRecord(**_strip_mongo_id(row)) for row in cursor]

    def search_sessions(self, *, user_id: str, query: str, limit: int = 20) -> list[dict]:
        regex = {"$regex": query, "$options": "i"}
        session_rows = list(
            self.sessions.find({"user_id": user_id, "title": regex})
            .sort("updated_at", -1)
            .limit(max(1, min(limit, 50)))
        )
        session_ids = {row["id"] for row in session_rows}
        message_rows = list(
            self.messages.find({"content": regex})
            .sort("created_at", -1)
            .limit(max(1, min(limit * 3, 150)))
        )
        results: list[dict] = []
        sessions_by_id = {row["id"]: row for row in session_rows}

        for message in message_rows:
            session = sessions_by_id.get(message["session_id"])
            if session is None:
                session = self.sessions.find_one({"id": message["session_id"], "user_id": user_id})
            if not session:
                continue
            session_ids.add(session["id"])
            results.append(_search_result(session, message))
            if len(results) >= limit:
                return results

        for session in session_rows:
            if len(results) >= limit:
                break
            if any(item["session_id"] == session["id"] for item in results):
                continue
            latest_message = self.messages.find_one(
                {"session_id": session["id"]},
                sort=[("created_at", -1)],
            )
            results.append(_search_result(session, latest_message or {}))
        return results

    def create_run(
        self,
        *,
        session_id: str,
        agent_id: str,
        metadata: dict | None = None,
        run_id: str | None = None,
    ) -> RunRecord:
        now = _utc_now()
        run = RunRecord(
            id=run_id or uuid4().hex,
            session_id=session_id,
            agent_id=agent_id,
            status="running",
            created_at=now,
            updated_at=now,
            metadata=metadata or {},
        )
        self.runs.insert_one({**run.model_dump(), "_id": run.id})
        self.touch_session(session_id)
        return run

    def update_run(
        self,
        run_id: str,
        *,
        status: str,
        error: str | None = None,
        metadata: dict | None = None,
    ) -> None:
        update = {"status": status, "error": error, "updated_at": _utc_now()}
        if metadata:
            update.update({f"metadata.{key}": value for key, value in metadata.items()})
        self.runs.update_one({"id": run_id}, {"$set": update})

    def merge_run_metadata(self, run_id: str, metadata: dict) -> None:
        if not metadata:
            return
        self.runs.update_one(
            {"id": run_id},
            {"$set": {**{f"metadata.{key}": value for key, value in metadata.items()}, "updated_at": _utc_now()}},
        )

    def get_run(self, run_id: str) -> RunRecord | None:
        row = _strip_mongo_id(self.runs.find_one({"id": run_id}))
        return RunRecord(**row) if row else None

    def list_runs(self, session_id: str, limit: int | None = None) -> list[RunRecord]:
        query = {"session_id": session_id}
        if limit and limit > 0:
            rows = list(self.runs.find(query).sort("created_at", -1).limit(limit))
            rows.reverse()
        else:
            rows = list(self.runs.find(query).sort("created_at", 1))
        return [RunRecord(**_strip_mongo_id(row)) for row in rows]

    def get_latest_run_for_user(self, user_id: str) -> RunRecord | None:
        session_ids = [row["id"] for row in self.sessions.find({"user_id": user_id}, {"id": 1})]
        if not session_ids:
            return None
        row = _strip_mongo_id(
            self.runs.find_one({"session_id": {"$in": session_ids}}, sort=[("created_at", -1)])
        )
        return RunRecord(**row) if row else None

    def get_latest_active_run(self, session_id: str) -> RunRecord | None:
        row = _strip_mongo_id(
            self.runs.find_one(
                {"session_id": session_id, "status": {"$in": ["pending", "running", "cancelling"]}},
                sort=[("created_at", -1)],
            )
        )
        return RunRecord(**row) if row else None

    def get_latest_terminal_run(self, session_id: str) -> RunRecord | None:
        row = _strip_mongo_id(
            self.runs.find_one(
                {"session_id": session_id, "status": {"$in": ["completed", "failed", "cancelled"]}},
                sort=[("created_at", -1)],
            )
        )
        return RunRecord(**row) if row else None

    def add_message(
        self,
        *,
        session_id: str,
        role: str,
        content: str,
        run_id: str | None = None,
        attachments: list[dict] | None = None,
    ) -> MessageRecord:
        message = MessageRecord(
            id=uuid4().hex,
            session_id=session_id,
            run_id=run_id,
            role=role,
            content=content,
            created_at=_utc_now(),
            attachments=attachments or [],
        )
        self.messages.insert_one({**message.model_dump(), "_id": message.id})
        self.touch_session(session_id)
        return message

    def list_messages(self, session_id: str, limit: int | None = None) -> list[MessageRecord]:
        query = {"session_id": session_id}
        if limit and limit > 0:
            rows = list(self.messages.find(query).sort("created_at", -1).limit(limit))
            rows.reverse()
        else:
            rows = list(self.messages.find(query).sort("created_at", 1))
        return [MessageRecord(**_strip_mongo_id(row)) for row in rows]

    def add_run_event(
        self,
        *,
        session_id: str,
        run_id: str,
        event_type: str,
        data: dict,
    ) -> RunEventRecord:
        event = RunEventRecord(
            id=uuid4().hex,
            session_id=session_id,
            run_id=run_id,
            event_type=event_type,
            data_json=json.dumps(data, ensure_ascii=False),
            created_at=_utc_now(),
        )
        self.run_events.insert_one({**event.model_dump(), "_id": event.id})
        return event

    def list_run_events(self, run_id: str, limit: int | None = None) -> list[RunEventRecord]:
        query = {"run_id": run_id}
        if limit and limit > 0:
            rows = list(self.run_events.find(query).sort("created_at", -1).limit(limit))
            rows.reverse()
        else:
            rows = list(self.run_events.find(query).sort("created_at", 1))
        return [RunEventRecord(**_strip_mongo_id(row)) for row in rows]

    def summarize_run_events(self, run_id: str) -> dict:
        pipeline = [
            {"$match": {"run_id": run_id}},
            {"$group": {"_id": "$event_type", "count": {"$sum": 1}}},
        ]
        counts = {row["_id"]: row["count"] for row in self.run_events.aggregate(pipeline)}
        return {
            "event_count": sum(counts.values()),
            "tool_calls": counts.get("tool:start", 0),
            "event_counts": counts,
        }

    def get_latest_user_message(self, session_id: str) -> MessageRecord | None:
        row = _strip_mongo_id(
            self.messages.find_one(
                {"session_id": session_id, "role": "user"},
                sort=[("created_at", -1)],
            )
        )
        return MessageRecord(**row) if row else None

    def get_session_detail(
        self,
        session_id: str,
        *,
        message_limit: int | None = 200,
        run_limit: int | None = 50,
    ) -> SessionDetail | None:
        session = self.get_session(session_id)
        if session is None:
            return None
        return SessionDetail(
            session=session,
            runs=self.list_runs(session_id, limit=run_limit),
            messages=self.list_messages(session_id, limit=message_limit),
            events=[],
        )


def _search_result(session: dict, message: dict) -> dict:
    return {
        "session_id": session.get("id", ""),
        "title": session.get("title", ""),
        "agent_id": session.get("agent_id", ""),
        "updated_at": session.get("updated_at", ""),
        "role": message.get("role"),
        "content": message.get("content", ""),
        "message_created_at": message.get("created_at"),
    }


_service = SessionService()


def get_session_service() -> SessionService:
    return _service

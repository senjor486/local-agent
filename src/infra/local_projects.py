"""Project organization for LocalAgent's local session runtime."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from src.infra.storage.local_mongo import get_local_mongo_store


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class LocalProjectService:
    """Store user-owned project folders beside the local session collections."""

    def __init__(self) -> None:
        self.store = get_local_mongo_store()

    @property
    def projects(self):
        return self.store.collection("local_projects")

    def initialize(self) -> None:
        self.store.initialize()
        self.projects.create_index([("user_id", 1), ("sort_order", 1), ("updated_at", -1)])

    def list_projects(self, user_id: str) -> list[dict]:
        rows = self.projects.find({"user_id": user_id}).sort(
            [("sort_order", 1), ("updated_at", -1)]
        )
        return [self._normalize(row) for row in rows]

    def create(self, *, user_id: str, name: str, icon: str = "Folder") -> dict:
        now = _utc_now()
        project = {
            "id": uuid4().hex,
            "user_id": user_id,
            "name": name.strip(),
            "icon": icon.strip() or "Folder",
            "type": "custom",
            "sort_order": 100,
            "created_at": now,
            "updated_at": now,
        }
        self.projects.insert_one({**project, "_id": project["id"]})
        return project

    def get(self, project_id: str, user_id: str) -> dict | None:
        row = self.projects.find_one({"id": project_id, "user_id": user_id})
        return self._normalize(row) if row else None

    def update(self, project_id: str, user_id: str, *, name: str | None, icon: str | None) -> dict | None:
        changes = {"updated_at": _utc_now()}
        if name is not None:
            changes["name"] = name.strip()
        if icon is not None:
            changes["icon"] = icon.strip() or "Folder"
        self.projects.update_one({"id": project_id, "user_id": user_id}, {"$set": changes})
        return self.get(project_id, user_id)

    def delete(self, project_id: str, user_id: str) -> bool:
        return self.projects.delete_one({"id": project_id, "user_id": user_id}).deleted_count > 0

    @staticmethod
    def _normalize(row: dict) -> dict:
        result = dict(row)
        result.pop("_id", None)
        return result


_service: LocalProjectService | None = None


def get_local_project_service() -> LocalProjectService:
    global _service
    if _service is None:
        _service = LocalProjectService()
    return _service

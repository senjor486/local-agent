from __future__ import annotations

from pydantic import BaseModel, Field
from fastapi import APIRouter, Depends, HTTPException, Query, status

from src.api.deps.auth import require_current_user
from src.infra.auth import UserRecord
from src.infra.local_projects import get_local_project_service
from src.infra.session.service import get_session_service


router = APIRouter(prefix="/api/projects", tags=["projects"])


class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    icon: str = Field(default="Folder", max_length=32)


class ProjectUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    icon: str | None = Field(default=None, max_length=32)


@router.get("")
async def list_projects(current_user: UserRecord = Depends(require_current_user)) -> list[dict]:
    service = get_local_project_service()
    service.initialize()
    return service.list_projects(current_user.id)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_project(
    request: ProjectCreateRequest,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    service = get_local_project_service()
    service.initialize()
    return service.create(user_id=current_user.id, name=request.name, icon=request.icon)


@router.patch("/{project_id}")
async def update_project(
    project_id: str,
    request: ProjectUpdateRequest,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    project = get_local_project_service().update(
        project_id,
        current_user.id,
        name=request.name,
        icon=request.icon,
    )
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


@router.delete("/{project_id}")
async def delete_project(
    project_id: str,
    delete_sessions: bool = Query(False),
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    project_service = get_local_project_service()
    project = project_service.get(project_id, current_user.id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")

    session_service = get_session_service()
    session_ids = [
        session.id
        for session in session_service.list_sessions(user_id=current_user.id, limit=200)
        if session.metadata.get("project_id") == project_id
    ]
    if delete_sessions:
        for session_id in session_ids:
            session_service.delete_session(session_id, user_id=current_user.id)
    else:
        for session_id in session_ids:
            session_service.merge_session_metadata(session_id, {"project_id": None})

    if not project_service.delete(project_id, current_user.id):
        raise HTTPException(status_code=500, detail="Project deletion failed")
    return {"status": "deleted", "session_count": len(session_ids), "sessions_deleted": delete_sessions}

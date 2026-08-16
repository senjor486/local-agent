from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from src.api.deps.auth import require_current_user
from src.infra.auth import UserRecord
from src.infra.local_agents import list_local_agents
from src.infra.session.service import get_session_service


router = APIRouter(prefix="/api", tags=["sessions"])


@router.get("/agents")
async def get_agents(current_user: UserRecord = Depends(require_current_user)) -> list[dict[str, Any]]:
    del current_user
    return list_local_agents()


@router.get("/sessions")
async def get_sessions(
    limit: int = Query(default=20, ge=1, le=100),
    project_id: str | None = Query(default=None),
    favorites_only: bool = Query(default=False),
    current_user: UserRecord = Depends(require_current_user),
) -> list[dict]:
    service = get_session_service()
    sessions = service.list_sessions(user_id=current_user.id, limit=limit)
    if project_id == "none":
        sessions = [session for session in sessions if not session.metadata.get("project_id")]
    elif project_id:
        sessions = [
            session for session in sessions if session.metadata.get("project_id") == project_id
        ]
    if favorites_only:
        sessions = [session for session in sessions if session.metadata.get("is_favorite") is True]
    return [session.model_dump() for session in sessions]


@router.patch("/sessions/{session_id}/project")
async def move_session_to_project(
    session_id: str,
    body: dict[str, str | None],
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    service = get_session_service()
    session = service.get_session(session_id)
    if session is None or session.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Session not found")
    project_id = body.get("project_id")
    if project_id:
        from src.infra.local_projects import get_local_project_service

        if get_local_project_service().get(project_id, current_user.id) is None:
            raise HTTPException(status_code=404, detail="Project not found")
    service.merge_session_metadata(session_id, {"project_id": project_id})
    updated = service.get_session(session_id)
    return updated.model_dump() if updated else {"id": session_id, "project_id": project_id}


@router.patch("/sessions/{session_id}/favorite")
async def set_session_favorite(
    session_id: str,
    body: dict[str, bool],
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    service = get_session_service()
    session = service.get_session(session_id)
    if session is None or session.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Session not found")
    is_favorite = bool(body.get("is_favorite", False))
    service.merge_session_metadata(session_id, {"is_favorite": is_favorite})
    updated = service.get_session(session_id)
    return updated.model_dump() if updated else {"id": session_id, "is_favorite": is_favorite}


@router.get("/sessions/{session_id}")
async def get_session_detail(
    session_id: str,
    message_limit: int = Query(default=200, ge=1, le=1000),
    run_limit: int = Query(default=50, ge=1, le=200),
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    service = get_session_service()
    detail = service.get_session_detail(
        session_id,
        message_limit=message_limit,
        run_limit=run_limit,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if detail.session.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="You do not have access to this session.")
    return detail.model_dump()


@router.delete("/sessions/{session_id}", status_code=204)
async def delete_session(
    session_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> None:
    service = get_session_service()
    session = service.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="You do not have access to this session.")
    latest_active = service.get_latest_active_run(session_id)
    if latest_active is not None:
        from src.infra.local_task import get_local_task_manager

        await get_local_task_manager().cancel_session(session_id, user_id=current_user.id)
    if not service.delete_session(session_id, user_id=current_user.id):
        raise HTTPException(status_code=404, detail="Session not found")

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from src.api.deps.auth import require_current_user
from src.infra.auth import UserRecord
from src.infra.team.manager import get_team_manager


router = APIRouter(prefix="/api/teams", tags=["teams"])


@router.get("")
async def list_teams(
    limit: int = Query(default=100, ge=1, le=200),
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    result = await get_team_manager().list_teams(owner_user_id=current_user.id, limit=limit)
    return result.model_dump(mode="json")


@router.get("/{team_id}")
async def get_team(
    team_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    try:
        team = await get_team_manager().get_team(team_id, owner_user_id=current_user.id)
    except Exception:
        raise HTTPException(status_code=404, detail="Team not found")
    return team.model_dump(mode="json")


@router.delete("/{team_id}", status_code=204)
async def delete_team(
    team_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> None:
    try:
        deleted = await get_team_manager().delete_team(team_id, owner_user_id=current_user.id)
    except Exception:
        raise HTTPException(status_code=404, detail="Team not found")
    if not deleted:
        raise HTTPException(status_code=404, detail="Team not found")

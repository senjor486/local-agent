"""Persona preset API."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from src.api.deps import require_permissions
from src.infra.persona_preset.manager import PersonaPresetManager
from src.kernel.exceptions import AuthorizationError, NotFoundError
from src.kernel.schemas.persona_preset import (
    PersonaPreset,
    PersonaPresetCreate,
    PersonaPresetListResponse,
    PersonaPresetPreferenceUpdate,
    PersonaPresetSnapshot,
    PersonaPresetUpdate,
)
from src.kernel.schemas.user import TokenPayload

router = APIRouter(prefix="/api/persona-presets", tags=["persona-presets"])


def _is_admin(user: TokenPayload) -> bool:
    return "admin" in set(user.roles or []) or "persona_preset:admin" in set(user.permissions or [])


def _manager() -> PersonaPresetManager:
    return PersonaPresetManager()


@router.get("/", response_model=PersonaPresetListResponse)
async def list_persona_presets(
    scope: str | None = None,
    status: str | None = None,
    tag: str | None = None,
    q: str | None = None,
    favorite: bool | None = None,
    pinned: bool | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=200),
    user: TokenPayload = Depends(require_permissions("persona_preset:read")),
):
    manager = _manager()
    kwargs = dict(
        user_id=user.sub,
        is_admin=_is_admin(user),
        scope=scope,
        status=status,
        tag=tag,
        q=q,
        favorite=favorite,
        pinned=pinned,
        skip=skip,
        limit=limit,
    )
    return PersonaPresetListResponse(
        presets=await manager.list_presets(**kwargs),
        total=await manager.count_presets(**kwargs),
        skip=skip,
        limit=limit,
    )


@router.post("/", response_model=PersonaPreset)
async def create_persona_preset(
    preset_data: PersonaPresetCreate,
    user: TokenPayload = Depends(require_permissions("persona_preset:write")),
):
    try:
        return await _manager().create_preset(
            preset_data, user_id=user.sub, is_admin=_is_admin(user)
        )
    except AuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/batch", response_model=list[PersonaPreset])
async def batch_create_persona_presets(
    items: Annotated[list[PersonaPresetCreate], Body(max_length=500)],
    user: TokenPayload = Depends(require_permissions("persona_preset:write")),
):
    return await _manager().batch_create_presets(
        items, user_id=user.sub, is_admin=_is_admin(user)
    )


@router.get("/{preset_id}", response_model=PersonaPreset)
async def get_persona_preset(
    preset_id: str,
    user: TokenPayload = Depends(require_permissions("persona_preset:read")),
):
    try:
        return await _manager().get_preset(
            preset_id, user_id=user.sub, is_admin=_is_admin(user)
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="persona_preset_not_found") from exc


@router.put("/{preset_id}", response_model=PersonaPreset)
async def update_persona_preset(
    preset_id: str,
    preset_data: PersonaPresetUpdate,
    user: TokenPayload = Depends(require_permissions("persona_preset:write")),
):
    try:
        return await _manager().update_preset(
            preset_id, preset_data, user_id=user.sub, is_admin=_is_admin(user)
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="persona_preset_not_found") from exc
    except AuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.delete("/{preset_id}")
async def delete_persona_preset(
    preset_id: str,
    user: TokenPayload = Depends(require_permissions("persona_preset:write")),
):
    try:
        await _manager().delete_preset(
            preset_id, user_id=user.sub, is_admin=_is_admin(user)
        )
        return {"status": "deleted"}
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="persona_preset_not_found") from exc
    except AuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/{preset_id}/copy", response_model=PersonaPreset)
async def copy_persona_preset(
    preset_id: str,
    user: TokenPayload = Depends(require_permissions("persona_preset:write")),
):
    try:
        return await _manager().copy_preset(
            preset_id, user_id=user.sub, is_admin=_is_admin(user)
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="persona_preset_not_found") from exc


@router.post("/{preset_id}/use", response_model=PersonaPresetSnapshot)
async def use_persona_preset(
    preset_id: str,
    user: TokenPayload = Depends(require_permissions("persona_preset:read")),
):
    try:
        return await _manager().use_preset(
            preset_id, user_id=user.sub, is_admin=_is_admin(user)
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="persona_preset_not_found") from exc


@router.patch("/{preset_id}/preference", response_model=PersonaPreset)
async def update_persona_preset_preference(
    preset_id: str,
    preference: PersonaPresetPreferenceUpdate,
    user: TokenPayload = Depends(require_permissions("persona_preset:read")),
):
    try:
        return await _manager().update_preference(
            preset_id,
            user_id=user.sub,
            is_admin=_is_admin(user),
            is_favorite=preference.is_favorite,
            is_pinned=preference.is_pinned,
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="persona_preset_not_found") from exc

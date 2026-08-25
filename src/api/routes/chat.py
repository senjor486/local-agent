from __future__ import annotations

import json
from uuid import uuid4
from typing import AsyncGenerator

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.api.deps.auth import require_current_user
from src.infra.auth import UserRecord
from src.infra.chat.user_message_timestamp import format_user_message_with_timestamp
from src.infra.local_task import get_local_task_manager
from src.infra.rate_limit import RedisFixedWindowLimiter
from src.infra.task.concurrency import ConcurrencyResult, get_concurrency_limiter
from src.infra.session.service import get_session_service
from src.infra.persona_preset.manager import PersonaPresetManager
from src.kernel.exceptions import AuthorizationError, NotFoundError
from src.kernel.schemas.persona_preset import PersonaPresetSnapshot
from src.kernel.config import settings


router = APIRouter(prefix="/api/chat", tags=["chat"])


class ChatStreamRequest(BaseModel):
    message: str = Field(min_length=1)
    agent_id: str = "fast"
    team_id: str | None = None
    session_id: str | None = None
    project_id: str | None = None
    user_timezone: str | None = None
    attachments: list[dict] = Field(default_factory=list)
    persona_preset_id: str | None = None
    persona_snapshot: PersonaPresetSnapshot | None = None
    clear_persona: bool = False


def _sse(event: dict) -> str:
    data = event.get("data", {})
    payload = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    lines = []
    event_id = event.get("id")
    if event_id:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event.get('event', 'message')}")
    lines.append(f"data: {payload}")
    return "\n".join(lines) + "\n\n"


def _default_title(message: str) -> str:
    snippet = " ".join(message.strip().split())[:80]
    return snippet or "新会话"


def _require_owned_session(session_id: str, current_user: UserRecord):
    service = get_session_service()
    session = service.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="You do not have access to this session.")
    return session


async def _resolve_persona(
    request: ChatStreamRequest,
    current_user: UserRecord,
    *,
    session_snapshot: dict | None = None,
) -> PersonaPresetSnapshot | None:
    if request.clear_persona:
        return None
    if not request.persona_preset_id:
        raw = session_snapshot
        return PersonaPresetSnapshot.model_validate(raw) if isinstance(raw, dict) else None
    try:
        return await PersonaPresetManager().use_preset(
            request.persona_preset_id,
            user_id=current_user.id,
            is_admin="admin" in set(current_user.roles or []),
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail="persona_preset_not_found") from exc
    except AuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/stream")
async def chat_stream(
    request: ChatStreamRequest,
    current_user: UserRecord = Depends(require_current_user),
    ) -> dict:
    service = get_session_service()
    user_id = current_user.id
    created_session = False

    rate = await RedisFixedWindowLimiter().check(
        f"chat:user:{user_id}",
        limit=settings.CHAT_RATE_LIMIT_PER_MINUTE,
        window_seconds=settings.CHAT_RATE_LIMIT_WINDOW_SECONDS,
    )
    if not rate.allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many chat requests. Please retry later.",
            headers={"Retry-After": str(rate.retry_after)},
        )

    if request.session_id:
        session = _require_owned_session(request.session_id, current_user)
        snapshot = await _resolve_persona(
            request, current_user, session_snapshot=session.metadata.get("persona_snapshot")
        )
        if snapshot is not None:
            request.persona_snapshot = snapshot
            request.persona_preset_id = snapshot.preset_id
            service.merge_session_metadata(
                session.id,
                {
                    "persona_preset_id": snapshot.preset_id,
                    "persona_preset_name": snapshot.name,
                    "persona_avatar": snapshot.avatar,
                    "persona_snapshot": snapshot.model_dump(mode="json"),
                    "enabled_skills": snapshot.skill_names,
                },
            )
        elif request.clear_persona:
            service.merge_session_metadata(
                session.id,
                {
                    "persona_preset_id": None,
                    "persona_preset_name": None,
                    "persona_avatar": None,
                    "persona_snapshot": None,
                    "enabled_skills": None,
                },
            )
        if request.team_id:
            service.merge_session_metadata(session.id, {"team_id": request.team_id})
    else:
        if request.project_id:
            from src.infra.local_projects import get_local_project_service

            if get_local_project_service().get(request.project_id, user_id) is None:
                raise HTTPException(status_code=404, detail="Project not found")
        request.persona_snapshot = await _resolve_persona(request, current_user)
        session_metadata = {
            **({"team_id": request.team_id} if request.team_id else {}),
            **({"project_id": request.project_id} if request.project_id else {}),
        }
        if request.persona_snapshot is not None:
            session_metadata.update(
                {
                    "persona_preset_id": request.persona_snapshot.preset_id,
                    "persona_preset_name": request.persona_snapshot.name,
                    "persona_avatar": request.persona_snapshot.avatar,
                    "persona_snapshot": request.persona_snapshot.model_dump(mode="json"),
                    "enabled_skills": request.persona_snapshot.skill_names,
                }
            )
        session = service.create_session(
            user_id=user_id,
            agent_id=request.agent_id,
            title=_default_title(request.message),
            metadata=session_metadata or None,
        )
        created_session = True

    # Attachments are explicit per request. Do not infer them from words such as
    # "image" or "图片": doing so can leak uploads from another session.
    attachments = list(request.attachments or [])

    reserved_run_id = uuid4().hex
    concurrency = await get_concurrency_limiter().try_acquire_without_queue(
        user_id=user_id,
        roles=current_user.roles,
        run_id=reserved_run_id,
    )
    if concurrency.result != ConcurrencyResult.STARTED:
        if created_session:
            service.delete_session(session.id, user_id=user_id)
        raise HTTPException(
            status_code=429,
            detail={
                "message": "Your active task limit has been reached.",
                "active_count": concurrency.active_count,
                "limit": concurrency.max_concurrent,
                "retry_after": 5,
            },
            headers={"Retry-After": "5"},
        )

    try:
        run = service.create_run(
            session_id=session.id,
            agent_id=request.agent_id,
            metadata={"recovery": False},
            run_id=reserved_run_id,
        )
        service.add_message(
            session_id=session.id,
            run_id=run.id,
            role="user",
            content=request.message,
            attachments=attachments,
        )

        formatted_message = format_user_message_with_timestamp(
            request.message,
            request.user_timezone or "Asia/Shanghai",
        )

        await get_local_task_manager().submit(
            session_id=session.id,
            run_id=run.id,
            agent_id=request.agent_id,
            message=formatted_message,
            user_id=user_id,
            attachments=attachments,
            team_id=request.team_id,
            persona_system_prompt=(
                request.persona_snapshot.system_prompt if request.persona_snapshot else None
            ),
            enabled_skills=(
                request.persona_snapshot.skill_names if request.persona_snapshot else None
            ),
            roles=current_user.roles,
            concurrency_reserved=True,
        )
    except Exception as exc:
        service.update_run(
            reserved_run_id,
            status="failed",
            error=str(exc),
            metadata={"recoverable": True, "error_code": type(exc).__name__},
        )
        await get_concurrency_limiter().release(user_id, reserved_run_id, dequeue=False)
        raise

    return {
        "session_id": session.id,
        "run_id": run.id,
        "status": "pending",
    }


@router.get("/sessions/{session_id}/stream")
async def session_stream(
    request: Request,
    session_id: str,
    run_id: str = Query(...),
    current_user: UserRecord = Depends(require_current_user),
) -> StreamingResponse:
    _require_owned_session(session_id, current_user)

    async def event_stream() -> AsyncGenerator[str, None]:
        async for event in get_local_task_manager().stream_events(
            session_id=session_id,
            run_id=run_id,
        ):
            if await request.is_disconnected():
                return
            if event.get("event") == "heartbeat":
                yield ": heartbeat\n\n"
                continue
            yield _sse(event)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/sessions/{session_id}/status")
async def get_session_status(
    session_id: str,
    run_id: str | None = Query(default=None),
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    _require_owned_session(session_id, current_user)
    service = get_session_service()

    run = service.get_run(run_id) if run_id else service.get_latest_active_run(session_id)
    if run is not None and run.session_id != session_id:
        raise HTTPException(status_code=404, detail="Run not found")
    if run is None:
        run = service.get_latest_terminal_run(session_id)
    if run is None:
        return {"session_id": session_id, "run_id": run_id, "status": "idle", "error": None}
    summary = service.summarize_run_events(run.id)

    return {
        "session_id": session_id,
        "run_id": run.id,
        "status": run.status,
        "error": run.error,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
        "metadata": run.metadata,
        **summary,
    }


@router.get("/runs/{run_id}/events")
async def get_run_events(
    run_id: str,
    limit: int = Query(default=200, ge=1, le=1000),
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    service = get_session_service()
    run = service.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    _require_owned_session(run.session_id, current_user)
    summary = service.summarize_run_events(run_id)
    events = service.list_run_events(run_id, limit=limit)
    return {
        "run_id": run_id,
        "events": [event.model_dump() for event in events],
        "limit": limit,
        "total": summary.get("event_count", len(events)),
        "truncated": summary.get("event_count", len(events)) > len(events),
    }


@router.get("/runs/{run_id}/runtime")
async def get_run_runtime(
    run_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    service = get_session_service()
    run = service.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    _require_owned_session(run.session_id, current_user)
    snapshot = await get_local_task_manager().get_runtime_snapshot(run_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Runtime snapshot not found")
    return snapshot


@router.post("/sessions/{session_id}/cancel")
async def cancel_session(
    session_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    _require_owned_session(session_id, current_user)
    return await get_local_task_manager().cancel_session(session_id, user_id=current_user.id)


@router.post("/runs/{run_id}/cancel")
async def cancel_run(
    run_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    service = get_session_service()
    run = service.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    _require_owned_session(run.session_id, current_user)
    return await get_local_task_manager().cancel_run(run_id, user_id=current_user.id)


@router.post("/sessions/{session_id}/resume")
async def resume_session(
    session_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    _require_owned_session(session_id, current_user)
    result = await get_local_task_manager().resume_session(session_id, current_user.id)
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("message", "Resume failed"))
    return result

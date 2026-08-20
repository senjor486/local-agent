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
        if request.team_id:
            service.merge_session_metadata(session.id, {"team_id": request.team_id})
    else:
        if request.project_id:
            from src.infra.local_projects import get_local_project_service

            if get_local_project_service().get(request.project_id, user_id) is None:
                raise HTTPException(status_code=404, detail="Project not found")
        session = service.create_session(
            user_id=user_id,
            agent_id=request.agent_id,
            title=_default_title(request.message),
            metadata={
                **({"team_id": request.team_id} if request.team_id else {}),
                **({"project_id": request.project_id} if request.project_id else {}),
            }
            or None,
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

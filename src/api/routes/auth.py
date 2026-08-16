from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from src.api.deps.auth import require_current_user
from src.infra.auth import UserRecord, get_auth_service
from src.infra.auth.service import AuthenticationError


router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=3)
    password: str = Field(min_length=8)


class RegisterRequest(LoginRequest):
    display_name: str | None = Field(default=None, max_length=50)


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register(request: RegisterRequest) -> dict:
    service = get_auth_service()
    try:
        user = service.create_user(
            username=request.username,
            password=request.password,
            display_name=request.display_name,
        )
    except AuthenticationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return service.issue_token_bundle(user).model_dump()


@router.post("/login")
async def login(request: LoginRequest) -> dict:
    service = get_auth_service()
    try:
        user = service.authenticate(
            username=request.username,
            password=request.password,
        )
    except AuthenticationError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    return service.issue_token_bundle(user).model_dump()


@router.get("/me")
async def me(current_user: UserRecord = Depends(require_current_user)) -> dict:
    return get_auth_service().to_public_user(current_user).model_dump()

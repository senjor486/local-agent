from __future__ import annotations

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.infra.auth import AuthenticationError, UserRecord, get_auth_service
from src.infra.role.storage import RoleStorage
from src.infra.utils.datetime import utc_now
from src.kernel.schemas.user import TokenPayload

bearer_scheme = HTTPBearer(auto_error=False)


async def _to_token_payload(user: UserRecord) -> TokenPayload:
    now = utc_now()
    roles: list[str] = []
    permissions: set[str] = set()
    try:
        role_storage = RoleStorage()
        for role_name in user.roles or []:
            role = await role_storage.get_by_name(role_name)
            if not role:
                continue
            roles.append(role.name)
            for permission in role.permissions:
                permissions.add(permission if isinstance(permission, str) else permission.value)
    except Exception:
        roles = list(user.roles or [])
        permissions = set()

    return TokenPayload(
        sub=user.id,
        username=user.username,
        roles=roles,
        permissions=sorted(permissions),
        exp=now,
        iat=now,
    )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> TokenPayload | None:
    if credentials is None or credentials.scheme.lower() != "bearer":
        return None

    try:
        user = get_auth_service().get_current_user(credentials.credentials)
    except AuthenticationError:
        return None
    return await _to_token_payload(user)


async def get_current_user_required(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> TokenPayload:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    try:
        user = get_auth_service().get_current_user(credentials.credentials)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc
    return await _to_token_payload(user)


get_current_user_optional = get_current_user


def require_permissions(*permissions: str):
    async def checker(user: TokenPayload = Depends(get_current_user_required)) -> TokenPayload:
        user_permissions = set(user.permissions)
        missing = [permission for permission in permissions if permission not in user_permissions]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing permissions: {', '.join(missing)}",
            )
        return user

    return checker


__all__ = [
    "bearer_scheme",
    "get_current_user",
    "get_current_user_optional",
    "get_current_user_required",
    "require_permissions",
]

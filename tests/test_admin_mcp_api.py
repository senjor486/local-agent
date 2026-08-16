from __future__ import annotations

import pytest
from fastapi import HTTPException

from src.api.routes.admin_mcp import _admin
from src.infra.mcp.storage_operations import _can_access_system_server
from src.kernel.schemas.user import TokenPayload


@pytest.mark.asyncio
async def test_admin_dependency_accepts_mcp_admin_permission() -> None:
    user = TokenPayload(sub="admin-1", username="admin", roles=["admin"], permissions=["mcp:admin"])
    assert await _admin(user) is user


@pytest.mark.asyncio
async def test_admin_dependency_rejects_regular_user() -> None:
    user = TokenPayload(sub="user-1", username="user", roles=["user"], permissions=[])
    with pytest.raises(HTTPException) as error:
        await _admin(user)
    assert error.value.status_code == 403


def test_system_mcp_visibility_is_role_scoped() -> None:
    assert _can_access_system_server(["user"], ["user"]) is True
    assert _can_access_system_server(["admin"], ["user"]) is False
    assert _can_access_system_server([], ["guest"]) is True
    assert _can_access_system_server(["admin"], ["user"], is_admin=True) is True

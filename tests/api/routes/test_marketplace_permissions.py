from __future__ import annotations

import pytest
from fastapi import HTTPException

from src.api.routes.settings import _require_marketplace_owner_or_admin
from src.kernel.schemas.user import TokenPayload


class _Skill:
    created_by = "owner-1"


class _Marketplace:
    async def get_marketplace_skill(self, _name: str):
        return _Skill()


@pytest.mark.asyncio
async def test_marketplace_owner_can_manage_own_skill(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.infra.skill.marketplace as marketplace_module

    monkeypatch.setattr(marketplace_module, "MarketplaceStorage", lambda: _Marketplace())
    user = TokenPayload(sub="owner-1", username="owner", roles=["user"], permissions=[])
    assert await _require_marketplace_owner_or_admin("owned", user)


@pytest.mark.asyncio
async def test_marketplace_regular_user_cannot_manage_foreign_skill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import src.infra.skill.marketplace as marketplace_module

    monkeypatch.setattr(marketplace_module, "MarketplaceStorage", lambda: _Marketplace())
    user = TokenPayload(sub="user-2", username="user", roles=["user"], permissions=[])
    with pytest.raises(HTTPException) as error:
        await _require_marketplace_owner_or_admin("foreign", user)
    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_marketplace_admin_can_manage_foreign_skill(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.infra.skill.marketplace as marketplace_module

    monkeypatch.setattr(marketplace_module, "MarketplaceStorage", lambda: _Marketplace())
    user = TokenPayload(
        sub="admin-1",
        username="admin",
        roles=["admin"],
        permissions=["marketplace:admin"],
    )
    assert await _require_marketplace_owner_or_admin("foreign", user)

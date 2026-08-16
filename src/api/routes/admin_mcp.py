from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from src.api.deps import get_current_user_required
from src.infra.mcp.storage import MCPStorage
from src.infra.role.storage import RoleStorage
from src.kernel.schemas.mcp import (
    MCPServerCreate,
    MCPServerResponse,
    MCPServerUpdate,
    MCPToolPolicyUpdate,
)
from src.kernel.schemas.user import TokenPayload


router = APIRouter(prefix="/api/admin/mcp", tags=["admin-mcp"])


class AdminMCPEnabled(BaseModel):
    enabled: bool


def _response(server: Any) -> MCPServerResponse:
    return MCPServerResponse(
        name=server.name,
        transport=server.transport,
        enabled=server.enabled,
        url=server.url,
        headers=server.headers,
        command=server.command,
        env_keys=server.env_keys or [],
        is_system=True,
        can_edit=True,
        allowed_roles=list(server.allowed_roles or []),
        role_quotas=dict(server.role_quotas or {}),
        created_at=server.created_at,
        updated_at=server.updated_at,
    )


async def _admin(user: TokenPayload = Depends(get_current_user_required)) -> TokenPayload:
    if "mcp:admin" not in set(user.permissions or []):
        raise HTTPException(status_code=403, detail="Missing permission: mcp:admin")
    return user


@router.get("/roles")
async def list_mcp_admin_roles(user: TokenPayload = Depends(_admin)) -> dict[str, Any]:
    roles = await RoleStorage().list_roles(limit=100)
    return {"roles": [{"name": role.name, "description": role.description or ""} for role in roles]}


@router.get("/")
async def list_system_mcp_servers(user: TokenPayload = Depends(_admin)) -> dict[str, Any]:
    servers = await MCPStorage().list_system_servers()
    return {"servers": [_response(server).model_dump(mode="json") for server in servers]}


@router.post("/", status_code=201)
async def create_system_mcp_server(
    payload: MCPServerCreate,
    user: TokenPayload = Depends(_admin),
) -> dict[str, Any]:
    storage = MCPStorage()
    if await storage.get_system_server(payload.name):
        raise HTTPException(status_code=409, detail=f"System MCP server '{payload.name}' already exists.")
    server = await storage.create_system_server(payload, user.sub)
    return _response(server).model_dump(mode="json")


@router.put("/{name}")
async def update_system_mcp_server(
    name: str,
    payload: MCPServerUpdate,
    user: TokenPayload = Depends(_admin),
) -> dict[str, Any]:
    server = await MCPStorage().update_system_server(name, payload, user.sub)
    if not server:
        raise HTTPException(status_code=404, detail="System MCP server not found.")
    return _response(server).model_dump(mode="json")


@router.patch("/{name}/toggle")
async def toggle_system_mcp_server(
    name: str,
    payload: AdminMCPEnabled,
    user: TokenPayload = Depends(_admin),
) -> dict[str, Any]:
    storage = MCPStorage()
    server = await storage.update_system_server(name, MCPServerUpdate(enabled=payload.enabled), user.sub)
    if not server:
        raise HTTPException(status_code=404, detail="System MCP server not found.")
    return _response(server).model_dump(mode="json")


@router.delete("/{name}")
async def delete_system_mcp_server(
    name: str,
    user: TokenPayload = Depends(_admin),
) -> dict[str, str]:
    if not await MCPStorage().delete_system_server(name):
        raise HTTPException(status_code=404, detail="System MCP server not found.")
    return {"message": f"System MCP server '{name}' deleted."}


@router.get("/{name}/tools")
async def discover_system_mcp_tools(
    name: str,
    user: TokenPayload = Depends(_admin),
) -> dict[str, Any]:
    tools, error = await MCPStorage().discover_server_tools(
        name,
        user.sub,
        user_roles=user.roles,
        is_admin=True,
    )
    return {"server_name": name, "tools": tools, "count": len(tools), "error": error}


@router.put("/{name}/tools/{tool_name}/policy")
async def update_system_mcp_tool_policy(
    name: str,
    tool_name: str,
    payload: MCPToolPolicyUpdate,
    user: TokenPayload = Depends(_admin),
) -> dict[str, Any]:
    storage = MCPStorage()
    if not await storage.get_system_server(name):
        raise HTTPException(status_code=404, detail="System MCP server not found.")
    policy = await storage.set_tool_policy(
        server_name=name,
        tool_name=tool_name,
        disabled=payload.disabled,
        allowed_roles=payload.allowed_roles,
        role_quotas=payload.role_quotas,
        updated_by=user.sub,
    )
    return policy.model_dump(mode="json")

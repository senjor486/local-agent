from __future__ import annotations

import asyncio
import json
import re
import shlex
from hashlib import sha1
from dataclasses import dataclass, field
from typing import Any

from src.infra.user_settings import UserRuntimeSettings
from src.kernel.config import settings as app_settings


OPENAI_TOOL_NAME_MAX_LENGTH = 64
MCP_TOOL_TIMEOUT_SECONDS = 60
_TOOL_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]+")


@dataclass
class LocalMCPTool:
    openai_name: str
    raw_name: str
    server_name: str
    description: str
    parameters: dict[str, Any]
    tool: Any

    def openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.openai_name,
                "description": self.description or f"MCP tool {self.raw_name}",
                "parameters": self.parameters,
            },
        }


@dataclass
class LocalMCPBridge:
    tools: dict[str, LocalMCPTool] = field(default_factory=dict)
    load_errors: list[str] = field(default_factory=list)
    loaded_servers: list[str] = field(default_factory=list)
    sandbox_servers: list[str] = field(default_factory=list)
    _client: Any | None = None

    @classmethod
    async def from_user_id(cls, user_id: str) -> "LocalMCPBridge":
        """Load MCP tools from the same MongoDB-backed runtime storage as DeepAgents."""
        bridge = cls()
        if not app_settings.ENABLE_MCP:
            return bridge

        try:
            from src.infra.envvar.storage import EnvVarStorage
            from src.infra.mcp.quota import resolve_user_mcp_access
            from src.infra.mcp.storage import MCPStorage

            user_roles, is_admin = await resolve_user_mcp_access(user_id)
            config = await MCPStorage().get_effective_config(
                user_id,
                user_roles=user_roles,
                is_admin=is_admin,
            )
            env_vars = await EnvVarStorage().get_decrypted_vars(user_id)
        except Exception as exc:
            bridge.load_errors.append(f"MCP 配置读取失败: {type(exc).__name__}: {exc}")
            return bridge

        servers = config.get("mcpServers", {})
        if not servers:
            return bridge
        return await cls.from_mcp_config(servers, env_vars=env_vars)

    @classmethod
    async def from_user_settings(cls, settings: UserRuntimeSettings) -> "LocalMCPBridge":
        bridge = cls()
        if not settings.mcp_enabled:
            return bridge

        enabled_servers = [
            server for server in settings.mcp_servers if bool(server.get("enabled", True))
        ]
        if not enabled_servers:
            return bridge

        try:
            from langchain_mcp_adapters.client import MultiServerMCPClient
        except ImportError:
            bridge.load_errors.append(
                "缺少 langchain-mcp-adapters 依赖，请重建 Docker 镜像或安装 requirements.txt。"
            )
            return bridge

        server_configs: dict[str, dict[str, Any]] = {}
        for server in enabled_servers:
            name = str(server.get("name") or "").strip()
            if not name:
                continue
            transport = _normalize_transport(
                str(server.get("transport") or server.get("type") or ""),
                has_url=bool(server.get("url")),
            )
            if server.get("url") and not server.get("command") and transport in {"stdio", "sandbox"}:
                transport = "streamable_http"
            if transport in {"stdio", "sandbox"}:
                bridge.sandbox_servers.append(name)
                continue
            try:
                server_configs[name] = _server_to_adapter_config(server)
            except ValueError as exc:
                bridge.load_errors.append(f"{name}: {exc}")

        if not server_configs:
            return bridge

        bridge.loaded_servers = list(server_configs)
        try:
            bridge._client = MultiServerMCPClient(server_configs)
        except Exception as exc:
            bridge.load_errors.append(f"MCP client 创建失败: {type(exc).__name__}: {exc}")
            return bridge

        used_names: set[str] = set()
        for server_name, server_config in server_configs.items():
            try:
                discovered_tools = await _load_server_tools(server_name, server_config)
            except Exception as exc:
                bridge.load_errors.append(
                    f"{server_name}: MCP 工具加载失败: {type(exc).__name__}: {exc}"
                )
                continue
            for tool in discovered_tools:
                raw_name = str(getattr(tool, "name", "") or "tool")
                openai_name = _make_openai_tool_name(server_name, raw_name, used_names)
                parameters = _tool_parameters_schema(tool)
                bridge.tools[openai_name] = LocalMCPTool(
                    openai_name=openai_name,
                    raw_name=raw_name,
                    server_name=server_name,
                    description=str(getattr(tool, "description", "") or ""),
                    parameters=parameters,
                    tool=tool,
                )
        return bridge

    @classmethod
    async def from_mcp_config(
        cls,
        servers: dict[str, dict[str, Any]],
        *,
        env_vars: dict[str, str] | None = None,
    ) -> "LocalMCPBridge":
        bridge = cls()
        if not servers:
            return bridge

        try:
            from langchain_mcp_adapters.client import MultiServerMCPClient
        except ImportError:
            bridge.load_errors.append(
                "缺少 langchain-mcp-adapters 依赖，请重建 Docker 镜像或安装 requirements.txt。"
            )
            return bridge

        server_configs: dict[str, dict[str, Any]] = {}
        for name, server in servers.items():
            server_name = str(name or server.get("name") or "").strip()
            if not server_name:
                continue
            transport = _normalize_transport(
                str(server.get("transport") or server.get("type") or ""),
                has_url=bool(server.get("url")),
            )
            if server.get("url") and not server.get("command") and transport in {"stdio", "sandbox"}:
                transport = "streamable_http"
            if transport in {"stdio", "sandbox"}:
                bridge.sandbox_servers.append(server_name)
                continue
            try:
                server_configs[server_name] = _server_to_adapter_config(server, env_vars=env_vars)
            except ValueError as exc:
                bridge.load_errors.append(f"{server_name}: {exc}")

        if not server_configs:
            return bridge

        bridge.loaded_servers = list(server_configs)
        try:
            bridge._client = MultiServerMCPClient(server_configs)
        except Exception as exc:
            bridge.load_errors.append(f"MCP client 创建失败: {type(exc).__name__}: {exc}")
            return bridge

        used_names: set[str] = set()
        for server_name, server_config in server_configs.items():
            try:
                discovered_tools = await _load_server_tools(server_name, server_config)
            except Exception as exc:
                bridge.load_errors.append(
                    f"{server_name}: MCP 工具加载失败: {type(exc).__name__}: {exc}"
                )
                continue
            for tool in discovered_tools:
                raw_name = str(getattr(tool, "name", "") or "tool")
                openai_name = _make_openai_tool_name(server_name, raw_name, used_names)
                parameters = _tool_parameters_schema(tool)
                bridge.tools[openai_name] = LocalMCPTool(
                    openai_name=openai_name,
                    raw_name=raw_name,
                    server_name=server_name,
                    description=str(getattr(tool, "description", "") or ""),
                    parameters=parameters,
                    tool=tool,
                )
        return bridge

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.openai_schema() for tool in self.tools.values()]

    def has_tool(self, name: str) -> bool:
        return name in self.tools

    def metadata(self, name: str) -> dict[str, str]:
        tool = self.tools.get(name)
        if tool is None:
            return {}
        return {
            "mcp_server": tool.server_name,
            "mcp_raw_name": tool.raw_name,
            "display_name": f"{tool.server_name}:{tool.raw_name}",
        }

    async def call(self, name: str, arguments: dict[str, Any]) -> str:
        tool = self.tools.get(name)
        if tool is None:
            raise KeyError(f"Unknown MCP tool: {name}")
        try:
            result = await asyncio.wait_for(
                tool.tool.ainvoke(arguments),
                timeout=MCP_TOOL_TIMEOUT_SECONDS,
            )
        except TimeoutError as exc:
            raise TimeoutError(
                f"MCP tool {tool.server_name}:{tool.raw_name} did not return a valid "
                f"JSON-RPC response within {MCP_TOOL_TIMEOUT_SECONDS}s. "
                "The MCP server may be hanging or writing non-JSON-RPC output to stdout."
            ) from exc
        return _stringify_tool_result(result)

    async def close(self) -> None:
        client = self._client
        self._client = None
        self.tools.clear()
        close = getattr(client, "close", None)
        if close is None:
            return
        maybe_result = close()
        if hasattr(maybe_result, "__await__"):
            await maybe_result


def _server_to_adapter_config(
    server: dict[str, Any],
    *,
    env_vars: dict[str, str] | None = None,
) -> dict[str, Any]:
    raw_transport = server.get("transport") or server.get("type") or ""
    transport = _normalize_transport(str(raw_transport).strip(), has_url=bool(server.get("url")))
    if server.get("url") and not server.get("command") and transport in {"stdio", "sandbox"}:
        transport = "streamable_http"
    if transport in {"stdio", "sandbox"}:
        command = str(server.get("command") or "").strip()
        if not command:
            raise ValueError(f"{transport} MCP server requires command.")
        command_parts = shlex.split(command)
        if not command_parts:
            raise ValueError(f"{transport} MCP server requires command.")
        env = dict(server.get("env") or {})
        if env_vars and server.get("env_keys"):
            for key in server.get("env_keys") or []:
                if key in env_vars:
                    env[key] = env_vars[key]
        return {
            "transport": "stdio",
            "command": command_parts[0],
            "args": [*command_parts[1:], *list(server.get("args") or [])],
            "env": env,
        }
    if transport in {"sse", "streamable_http"}:
        url = str(server.get("url") or "").strip()
        if not url:
            raise ValueError(f"{transport} MCP server requires url.")
        config: dict[str, Any] = {"transport": transport, "url": url}
        if server.get("headers"):
            config["headers"] = dict(server.get("headers") or {})
        return config
    raise ValueError(f"unsupported transport: {transport}")


def _normalize_transport(value: str, *, has_url: bool = False) -> str:
    normalized = value.replace("-", "_").lower()
    aliases = {
        "streamablehttp": "streamable_http",
        "streamable_http": "streamable_http",
        "http": "streamable_http",
        "url": "streamable_http",
        "sse": "sse",
        "sandbox": "sandbox",
        "stdio": "stdio",
    }
    if normalized:
        return aliases.get(normalized, normalized)
    return "streamable_http" if has_url else "stdio"


async def _load_server_tools(server_name: str, server_config: dict[str, Any]) -> list[Any]:
    from langchain_mcp_adapters.tools import load_mcp_tools

    return await load_mcp_tools(
        session=None,
        connection=server_config,  # type: ignore[arg-type]
        server_name=server_name,
    )


def _make_openai_tool_name(server_name: str, raw_name: str, used_names: set[str]) -> str:
    normalized_server = _normalize_name(server_name)
    normalized_tool = _normalize_name(raw_name.split(":", 1)[-1])
    full_name = f"mcp__{normalized_server}__{normalized_tool}"
    base = _bounded_tool_name(full_name)
    candidate = base
    index = 2
    while candidate in used_names:
        suffix = f"_{index}"
        candidate = f"{base[: OPENAI_TOOL_NAME_MAX_LENGTH - len(suffix)]}{suffix}"
        index += 1
    used_names.add(candidate)
    return candidate


def _bounded_tool_name(full_name: str) -> str:
    if len(full_name) <= OPENAI_TOOL_NAME_MAX_LENGTH:
        return full_name
    digest = sha1(full_name.encode("utf-8")).hexdigest()[:8]
    suffix = f"_{digest}"
    return f"{full_name[: OPENAI_TOOL_NAME_MAX_LENGTH - len(suffix)]}{suffix}"


def _normalize_name(value: str) -> str:
    cleaned = _TOOL_NAME_RE.sub("_", value.strip()).strip("_")
    return cleaned or "tool"


def _tool_parameters_schema(tool: Any) -> dict[str, Any]:
    args_schema = getattr(tool, "args_schema", None)
    if isinstance(args_schema, dict):
        schema = args_schema
    elif args_schema is not None and hasattr(args_schema, "model_json_schema"):
        schema = args_schema.model_json_schema()
    elif args_schema is not None and hasattr(args_schema, "schema"):
        schema = args_schema.schema()
    else:
        schema = getattr(tool, "args", None) or {}

    if not isinstance(schema, dict) or not schema:
        return {"type": "object", "properties": {}, "additionalProperties": True}
    return _clean_json_schema(schema)


def _clean_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    cleaned = json.loads(json.dumps(schema, default=str))
    cleaned.setdefault("type", "object")
    cleaned.setdefault("properties", {})
    for key in ("title", "$defs", "definitions"):
        cleaned.pop(key, None)
    return cleaned


def _stringify_tool_result(result: Any) -> str:
    if isinstance(result, str):
        return result
    try:
        return json.dumps(result, ensure_ascii=False, default=str)
    except TypeError:
        return str(result)

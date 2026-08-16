from __future__ import annotations

import io
import json
import re
import shlex
from typing import Any
from urllib.parse import quote
import zipfile

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from src.api.deps import get_current_user_required, require_permissions
from src.api.deps.auth import require_current_user
from src.infra.auth import UserRecord
from src.infra.user_settings import (
    LLMProfileActivate,
    LLMProfileCreate,
    LLMProfileToggle,
    MCPServerCreate,
    MCPServerToggle,
    SkillImport,
    SkillToggle,
    SkillUpdate,
    UserRuntimeSettingsUpdate,
    get_user_settings_service,
)
from src.kernel.schemas.mcp import (
    MCPServerCreate as RuntimeMCPServerCreate,
    MCPServerUpdate,
    MCPTransport,
)
from src.kernel.config import settings
from src.infra.logging import get_logger


router = APIRouter(prefix="/api/settings", tags=["settings"])
logger = get_logger(__name__)


class MemoryCreateRequest(BaseModel):
    content: str = Field(min_length=5, max_length=200_000)
    title: str | None = Field(default=None, max_length=80)
    summary: str | None = Field(default=None, max_length=300)
    context: str | None = Field(default="user", max_length=80)
    tags: list[str] = Field(default_factory=list, max_length=10)


class MarketplacePublishRequest(BaseModel):
    source_skill_name: str = Field(min_length=1, max_length=80)
    marketplace_name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    tags: list[str] = Field(default_factory=list, max_length=10)
    version: str = Field(default="1.0.0", max_length=30)


class MarketplaceActiveUpdate(BaseModel):
    is_active: bool


async def _require_marketplace_owner_or_admin(skill_name: str, user: Any) -> Any:
    """Return the Marketplace record when the caller may manage it."""
    from src.infra.skill.marketplace import MarketplaceStorage

    marketplace = MarketplaceStorage()
    skill = await marketplace.get_marketplace_skill(skill_name)
    if skill is None:
        raise HTTPException(status_code=404, detail="Marketplace Skill not found.")
    if skill.created_by != user.sub and "marketplace:admin" not in set(user.permissions):
        raise HTTPException(status_code=403, detail="Only the publisher or an administrator can manage this Marketplace Skill.")
    return marketplace


def _memory_backend_unavailable() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail="Memory is disabled or the MongoDB memory backend is unavailable.",
    )


async def _get_native_memory_backend():
    from src.infra.memory.tools import _get_backend
    from src.infra.memory.client.native import NativeMemoryBackend

    backend = await _get_backend()
    if not isinstance(backend, NativeMemoryBackend) or backend._collection is None:
        raise _memory_backend_unavailable()
    return backend


async def _public_memory_payload(backend: Any, document: dict[str, Any]) -> dict[str, Any]:
    from src.infra.memory.client.native.content import hydrate_memory_text
    from src.infra.memory.client.native.search import format_memory

    item = format_memory(document, 0.0)
    item["text"] = await hydrate_memory_text(backend, document)
    item["preview"] = str(document.get("content") or "")
    item["tags"] = list(document.get("tags") or [])
    item["context"] = document.get("context") or ""
    item["access_count"] = int(document.get("access_count") or 0)
    item["accessed_at"] = (
        document.get("accessed_at").isoformat()
        if hasattr(document.get("accessed_at"), "isoformat")
        else str(document.get("accessed_at") or "")
    )
    return item


async def _list_user_memories(user_id: str, query: str = "", memory_type: str = "") -> dict[str, Any]:
    backend = await _get_native_memory_backend()
    criteria: dict[str, Any] = {"user_id": user_id, "source": {"$ne": "session_summary"}}
    if memory_type.strip():
        criteria["memory_type"] = memory_type.strip()
    if query.strip():
        pattern = {"$regex": query.strip()[:100], "$options": "i"}
        criteria["$or"] = [{"title": pattern}, {"summary": pattern}, {"content": pattern}]

    documents = await (
        backend._collection.find(criteria)
        .sort("updated_at", -1)
        .limit(200)
        .to_list(length=200)
    )
    memories = [await _public_memory_payload(backend, document) for document in documents]
    by_type: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for memory in memories:
        by_type[memory["type"]] = by_type.get(memory["type"], 0) + 1
        by_source[memory["source"]] = by_source.get(memory["source"], 0) + 1
    return {
        "enabled": True,
        "backend": "native",
        "memories": memories,
        "count": len(memories),
        "by_type": by_type,
        "by_source": by_source,
        "embedding": bool(
            getattr(settings, "NATIVE_MEMORY_EMBEDDING_API_BASE", "")
            and getattr(settings, "NATIVE_MEMORY_EMBEDDING_API_KEY", "")
        ),
    }


def _sanitize_skill_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip()).strip("-._")
    return cleaned or "skill"


def _normalize_skill_file_path(value: str) -> str:
    normalized = value.replace("\\", "/").strip().lstrip("/")
    parts = [part for part in normalized.split("/") if part]
    if not parts or any(part in {".", ".."} for part in parts):
        raise HTTPException(status_code=400, detail="Invalid skill file path.")
    if parts[0] == "__meta__" or parts[-1] == "__meta__":
        raise HTTPException(status_code=400, detail="__meta__ is reserved.")
    return "/".join(parts)


def _extract_skill_description(content: str) -> str:
    text = content.lstrip()
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end > 0:
            frontmatter = text[3:end]
            for line in frontmatter.splitlines():
                if line.lower().strip().startswith("description:"):
                    return line.split(":", 1)[1].strip().strip("\"'")
    for line in content.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and not stripped.startswith("---"):
            return stripped[:160]
    return ""


def _parse_skill_meta(content: str, fallback_name: str) -> tuple[str, str, list[str]]:
    try:
        from src.infra.skill.parser import parse_skill_md, sanitize_skill_name

        parsed_name, description, tags = parse_skill_md(content)
        name = sanitize_skill_name(parsed_name or fallback_name)
        return name, description or _extract_skill_description(content), tags
    except Exception:
        return _sanitize_skill_name(fallback_name), _extract_skill_description(content), []


def _zip_member_should_skip(path: str) -> bool:
    return (
        not path
        or path.endswith("/")
        or path.startswith("__MACOSX/")
        or "/__MACOSX/" in path
        or path.endswith(".DS_Store")
        or path.endswith("Thumbs.db")
        or "/.git/" in path
        or path.startswith(".git/")
    )


def _strip_single_zip_root(paths: list[str]) -> str:
    roots = {path.split("/", 1)[0] for path in paths if "/" in path}
    if len(roots) == 1 and all("/" in path for path in paths):
        return next(iter(roots))
    return ""


def _safe_zip_rel_path(path: str, root: str = "") -> str | None:
    normalized = path.replace("\\", "/").lstrip("/")
    if root and normalized.startswith(f"{root}/"):
        normalized = normalized[len(root) + 1 :]
    parts = [part for part in normalized.split("/") if part]
    if not parts:
        return None
    if any(part in {".", ".."} for part in parts):
        raise HTTPException(status_code=400, detail=f"Unsafe ZIP member path: {path}")
    return "/".join(parts)


def _read_zip_skills(raw: bytes, fallback_name: str = "skill") -> list[dict[str, Any]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=400, detail="Invalid ZIP file.") from exc

    raw_paths = [
        info.filename.replace("\\", "/").lstrip("/")
        for info in archive.infolist()
        if not info.is_dir() and not _zip_member_should_skip(info.filename.replace("\\", "/").lstrip("/"))
    ]
    root = _strip_single_zip_root(raw_paths)
    text_files: dict[str, str] = {}
    for info in archive.infolist():
        if info.is_dir():
            continue
        path = info.filename.replace("\\", "/").lstrip("/")
        if _zip_member_should_skip(path):
            continue
        rel_path = _safe_zip_rel_path(path, root)
        if not rel_path:
            continue
        try:
            text_files[rel_path] = archive.read(info).decode("utf-8")
        except UnicodeDecodeError:
            # LocalAgent keeps text skill files in MongoDB; binary bundled assets can be added later.
            continue

    skills: list[dict[str, Any]] = []
    skill_md_paths = [path for path in text_files if path.split("/")[-1].lower() == "skill.md"]
    for skill_md_path in skill_md_paths:
        skill_root = skill_md_path.rsplit("/", 1)[0] if "/" in skill_md_path else ""
        skill_prefix = f"{skill_root}/" if skill_root else ""
        files = {
            path[len(skill_prefix) :]: content
            for path, content in text_files.items()
            if path.startswith(skill_prefix) and path[len(skill_prefix) :]
        }
        skill_md = files.get("SKILL.md") or files.get("skill.md") or ""
        fallback = skill_root.rsplit("/", 1)[-1] if skill_root else fallback_name
        skill_name, description, tags = _parse_skill_meta(skill_md, fallback)
        skills.append(
            {
                "name": skill_name,
                "description": description,
                "tags": tags,
                "files": files,
                "file_count": len(files),
                "path": skill_root,
            }
        )
    if not skills:
        raise HTTPException(status_code=400, detail="No SKILL.md found in ZIP.")
    return skills


def _parse_skill_names(value: Any) -> set[str] | None:
    if not value:
        return None
    if isinstance(value, (list, tuple, set)):
        names = {_sanitize_skill_name(str(item)) for item in value if str(item).strip()}
        return names or None
    try:
        loaded = json.loads(value)
        if isinstance(loaded, list):
            return {_sanitize_skill_name(str(item)) for item in loaded if str(item).strip()}
    except Exception:
        pass
    names = {_sanitize_skill_name(part) for part in str(value).split(",") if part.strip()}
    return names or None


def _parse_github_repo(repo_url: str) -> tuple[str, str]:
    match = re.search(r"github\.com[:/]+([^/\s]+)/([^/\s#?]+)", repo_url.strip())
    if not match:
        raise HTTPException(status_code=400, detail="GitHub URL must look like https://github.com/owner/repo.")
    owner = match.group(1)
    repo = match.group(2).removesuffix(".git")
    return owner, repo


def _normalize_runtime_transport(
    value: str,
    *,
    has_url: bool,
    has_command: bool = False,
) -> MCPTransport:
    normalized = (value or "").replace("-", "_").lower()
    if has_url and not has_command:
        return MCPTransport.STREAMABLE_HTTP
    aliases = {
        "streamablehttp": MCPTransport.STREAMABLE_HTTP,
        "streamable_http": MCPTransport.STREAMABLE_HTTP,
        "http": MCPTransport.STREAMABLE_HTTP,
        "url": MCPTransport.STREAMABLE_HTTP,
        "sse": MCPTransport.SSE,
        "sandbox": MCPTransport.SANDBOX,
        "stdio": MCPTransport.SANDBOX,
    }
    return aliases.get(normalized) or (MCPTransport.STREAMABLE_HTTP if has_url else MCPTransport.SANDBOX)


def _join_command(command: str, args: list[str] | None) -> str:
    base = command.strip()
    if not args:
        return base
    extra_args = [shlex.quote(str(arg)) for arg in args if str(arg).strip()]
    return " ".join([base, *extra_args]).strip()


def _normalize_env_keys(*values: Any) -> list[str]:
    keys: list[str] = []
    for value in values:
        if isinstance(value, dict):
            iterable = value.keys()
        elif isinstance(value, (list, tuple, set)):
            iterable = value
        elif isinstance(value, str):
            iterable = [part.strip() for part in value.split(",")]
        else:
            iterable = []
        for key in iterable:
            cleaned = str(key).strip()
            if cleaned and cleaned not in keys:
                keys.append(cleaned)
    return keys


async def _sync_disabled_skills_metadata(user_id: str, skills: list[dict[str, Any]]) -> None:
    """Keep LocalAgent-style SkillStorage enable state in user.metadata.disabled_skills."""
    from src.infra.skill.storage import SkillStorage
    from src.infra.user.storage import UserStorage

    disabled = [
        str(skill.get("name") or "").strip()
        for skill in skills
        if str(skill.get("name") or "").strip() and not skill.get("enabled", True)
    ]
    try:
        await UserStorage().update_metadata(user_id, {"disabled_skills": disabled})
    except Exception as exc:
        # Demo/local users can use non-ObjectId ids; keep settings-page state as
        # source of truth and still invalidate the SkillStorage cache below.
        logger.warning("Failed to sync disabled_skills metadata for user %s: %s", user_id, exc)
    await SkillStorage().invalidate_user_cache(user_id)


async def _sync_settings_skill_to_skill_store(user_id: str, skill: dict[str, Any]) -> None:
    """Write the settings-page Skill into the MongoDB-backed /skills/ store."""
    from src.infra.skill.storage import SkillStorage
    from src.infra.skill.types import InstalledFrom

    name = str(skill.get("name") or "").strip()
    if not name:
        return
    filename = str(skill.get("filename") or "SKILL.md").strip() or "SKILL.md"
    content = str(skill.get("content") or "")
    files = {
        _normalize_skill_file_path(str(path)): str(file_content)
        for path, file_content in (skill.get("files") or {}).items()
        if str(path).strip()
    }
    if not files and content.strip():
        files[_normalize_skill_file_path(filename)] = content
    if not files:
        return

    storage = SkillStorage()
    await storage.create_user_skill(
        skill_name=name,
        files=files,
        user_id=user_id,
        installed_from=InstalledFrom.MANUAL,
        enabled=bool(skill.get("enabled", True)),
    )


async def _load_skill_files(user_id: str, skill: dict[str, Any]) -> dict[str, str]:
    """Load the canonical multi-file Skill tree, falling back to legacy settings content."""
    from src.infra.skill.storage import SkillStorage

    name = str(skill.get("name") or "").strip()
    files: dict[str, str] = {}
    if name:
        try:
            files = await SkillStorage().get_skill_files(name, user_id)
        except Exception:
            files = {}
    if not files:
        files = {
            _normalize_skill_file_path(str(path)): str(file_content)
            for path, file_content in (skill.get("files") or {}).items()
            if str(path).strip()
        }
    if not files and skill.get("content"):
        filename = str(skill.get("filename") or "SKILL.md").strip() or "SKILL.md"
        files[_normalize_skill_file_path(filename)] = str(skill.get("content") or "")
    return files


def _skill_list_payload(skill: dict[str, Any], files: dict[str, str]) -> dict[str, Any]:
    primary = files.get("SKILL.md") or files.get("skill.md") or ""
    return {
        **{key: value for key, value in skill.items() if key not in {"content", "files"}},
        "content": primary,
        "files": files,
        "file_count": len(files),
        "file_paths": sorted(files.keys()),
    }


async def _delete_settings_skill_from_skill_store(user_id: str, skill: dict[str, Any] | None) -> None:
    if not skill:
        return
    name = str(skill.get("name") or "").strip()
    if not name:
        return
    from src.infra.skill.storage import SkillStorage

    await SkillStorage().delete_skill_and_meta(name, user_id)


async def _ensure_settings_skills_synced(user_id: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Migrate legacy settings-only skills into the MongoDB-backed skill store."""
    settings_service = get_user_settings_service()
    skills = settings_service.list_skills(user_id)
    warnings: list[str] = []
    for skill in skills:
        try:
            await _sync_settings_skill_to_skill_store(user_id, skill)
        except Exception as exc:
            name = str(skill.get("name") or "unknown")
            warning = f"{name}: {exc}"
            warnings.append(warning)
            logger.warning("Failed to sync settings skill for user %s: %s", user_id, warning)
    await _sync_disabled_skills_metadata(user_id, skills)
    return skills, warnings


def _server_to_public(server: Any) -> dict[str, Any]:
    return {
        "id": server.name,
        "name": server.name,
        "transport": server.transport.value,
        "enabled": server.enabled,
        "url": server.url or "",
        "headers": server.headers or {},
        "command": server.command or "",
        "args": [],
        "env": {},
        "env_keys": server.env_keys or [],
        "is_system": getattr(server, "is_system", False),
        "can_edit": not getattr(server, "is_system", False),
        "created_at": getattr(server, "created_at", None),
        "updated_at": getattr(server, "updated_at", None),
    }


async def _migrate_legacy_mcp_settings(user_id: str) -> None:
    """Move old settings-page MCP records into the runtime MCPStorage collection."""
    from src.infra.envvar.storage import EnvVarStorage
    from src.infra.mcp.storage import MCPStorage

    legacy_servers = get_user_settings_service().list_mcp_servers(user_id)
    if not legacy_servers:
        return

    storage = MCPStorage()
    env_storage = EnvVarStorage()
    for item in legacy_servers:
        name = str(item.get("name") or "").strip()
        if not name or await storage.get_user_server(name, user_id):
            continue
        try:
            env = {str(k): str(v) for k, v in (item.get("env") or {}).items() if str(k).strip()}
            if env:
                await env_storage.set_vars_bulk(user_id, env)
            transport = _normalize_runtime_transport(
                str(item.get("transport") or ""),
                has_url=bool(item.get("url")),
                has_command=bool(item.get("command")),
            )
            command = _join_command(str(item.get("command") or ""), item.get("args") or [])
            create = RuntimeMCPServerCreate(
                name=name,
                transport=transport,
                enabled=bool(item.get("enabled", True)),
                url=item.get("url") or None,
                headers=item.get("headers") or None,
                command=command or None,
                env_keys=_normalize_env_keys(env, item.get("env_keys")),
            )
            await storage.create_user_server(create, user_id)
            get_user_settings_service().delete_mcp_server_by_name(user_id, name)
        except Exception:
            # A bad legacy entry should not block listing valid runtime MCP servers.
            continue


async def _list_runtime_mcp_servers(user_id: str) -> list[dict[str, Any]]:
    from src.infra.mcp.storage import MCPStorage

    await _migrate_legacy_mcp_settings(user_id)
    storage = MCPStorage()
    servers = await storage.list_user_servers(user_id)
    for server in list(servers):
        if (
            server.url
            and not server.command
            and server.transport == MCPTransport.SANDBOX
        ):
            await storage.update_user_server(
                server.name,
                MCPServerUpdate(transport=MCPTransport.STREAMABLE_HTTP),
                user_id,
            )
    servers = await storage.list_user_servers(user_id)
    return [_server_to_public(server) for server in servers]


async def _refresh_current_sandbox_mcp(user_id: str) -> None:
    """Best-effort refresh for command-based MCP servers in an already-running sandbox."""
    try:
        from src.infra.envvar.sync import sync_envvar_change

        await sync_envvar_change(user_id)
    except Exception as exc:
        logger.warning("Failed to refresh sandbox MCP for user %s: %s", user_id, exc)


@router.get("")
async def get_settings(current_user: UserRecord = Depends(require_current_user)) -> dict:
    return get_user_settings_service().public_view(current_user.id)


@router.put("")
async def update_settings(
    payload: UserRuntimeSettingsUpdate,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    get_user_settings_service().save(current_user.id, payload)
    return get_user_settings_service().public_view(current_user.id)


@router.get("/memory")
async def list_memories(
    query: str = "",
    memory_type: str = "",
    current_user: UserRecord = Depends(require_current_user),
) -> dict[str, Any]:
    if not settings.ENABLE_MEMORY:
        return {
            "enabled": False,
            "backend": "none",
            "memories": [],
            "count": 0,
            "by_type": {},
            "by_source": {},
            "embedding": False,
        }
    return await _list_user_memories(current_user.id, query, memory_type)


@router.post("/memory")
async def create_memory(
    payload: MemoryCreateRequest,
    current_user: UserRecord = Depends(require_current_user),
) -> dict[str, Any]:
    backend = await _get_native_memory_backend()
    result = await backend.retain(
        current_user.id,
        payload.content.strip(),
        context=payload.context,
        title=payload.title.strip() if payload.title else None,
        summary=payload.summary.strip() if payload.summary else None,
        tags=[str(tag).strip() for tag in payload.tags if str(tag).strip()][:5] or None,
    )
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error") or "Failed to store memory.")
    return {"result": result, **await _list_user_memories(current_user.id)}


@router.delete("/memory/{memory_id}")
async def delete_memory(
    memory_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict[str, Any]:
    backend = await _get_native_memory_backend()
    result = await backend.delete(current_user.id, memory_id)
    if not result.get("success"):
        raise HTTPException(status_code=404, detail=result.get("error") or "Memory not found.")
    return {"result": result, **await _list_user_memories(current_user.id)}


@router.get("/llm-profiles")
async def list_llm_profiles(current_user: UserRecord = Depends(require_current_user)) -> dict:
    return {"profiles": get_user_settings_service().list_llm_profiles(current_user.id)}


@router.post("/llm-profiles")
async def add_llm_profile(
    payload: LLMProfileCreate,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    return {"profiles": get_user_settings_service().add_llm_profile(current_user.id, payload)}


@router.patch("/llm-profiles/{profile_id}")
async def toggle_llm_profile(
    profile_id: str,
    payload: LLMProfileToggle,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    return {
        "profiles": get_user_settings_service().set_llm_profile_enabled(
            current_user.id,
            profile_id,
            payload.enabled,
        )
    }


@router.post("/llm-profiles/{profile_id}/activate")
async def activate_llm_profile(
    profile_id: str,
    payload: LLMProfileActivate,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    del payload
    return {"profiles": get_user_settings_service().activate_llm_profile(current_user.id, profile_id)}


@router.delete("/llm-profiles/{profile_id}")
async def delete_llm_profile(
    profile_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    return {"profiles": get_user_settings_service().delete_llm_profile(current_user.id, profile_id)}


@router.get("/mcp")
async def list_mcp_servers(current_user: UserRecord = Depends(require_current_user)) -> dict:
    return {"servers": await _list_runtime_mcp_servers(current_user.id)}


@router.post("/mcp")
async def add_mcp_server(
    payload: MCPServerCreate,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    return {"servers": await _upsert_runtime_mcp_server(payload, current_user.id)}


async def _upsert_runtime_mcp_server(
    payload: MCPServerCreate,
    user_id: str,
    *,
    existing_name: str | None = None,
) -> list[dict[str, Any]]:
    from src.infra.envvar.storage import EnvVarStorage
    from src.infra.mcp.storage import MCPStorage

    storage = MCPStorage()
    env = {str(k): str(v) for k, v in (payload.env or {}).items() if str(k).strip()}
    if env:
        await EnvVarStorage().set_vars_bulk(user_id, env)

    command = _join_command(payload.command, payload.args)
    transport = _normalize_runtime_transport(
        payload.transport,
        has_url=bool(payload.url),
        has_command=bool(command),
    )
    name = payload.name.strip()
    target_name = existing_name or name
    create = RuntimeMCPServerCreate(
        name=name,
        transport=transport,
        enabled=payload.enabled,
        url=payload.url or None,
        headers=payload.headers or None,
        command=command or None,
        env_keys=_normalize_env_keys(env, payload.env_keys),
    )
    existing = await storage.get_user_server(target_name, user_id)
    if existing_name and existing_name != name:
        conflict = await storage.get_user_server(name, user_id)
        if conflict:
            raise HTTPException(status_code=409, detail=f"MCP server '{name}' already exists.")
        if existing:
            await storage.delete_user_server(existing_name, user_id)
            get_user_settings_service().delete_mcp_server_by_name(user_id, existing_name)
        await storage.create_user_server(create, user_id)
        await _refresh_current_sandbox_mcp(user_id)
        return await _list_runtime_mcp_servers(user_id)
    if existing:
        await storage.update_user_server(
            target_name,
            MCPServerUpdate(
                transport=transport,
                enabled=payload.enabled,
                url=payload.url or None,
                headers=payload.headers or None,
                command=command or None,
                env_keys=_normalize_env_keys(env, payload.env_keys, existing.env_keys),
            ),
            user_id,
        )
    else:
        await storage.create_user_server(create, user_id)
    await _refresh_current_sandbox_mcp(user_id)
    return await _list_runtime_mcp_servers(user_id)


@router.put("/mcp/{server_id}")
async def update_mcp_server(
    server_id: str,
    payload: MCPServerCreate,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    from src.infra.mcp.storage import MCPStorage

    existing = await MCPStorage().get_user_server(server_id, current_user.id)
    if not existing:
        raise HTTPException(status_code=404, detail="MCP server not found.")
    return {
        "servers": await _upsert_runtime_mcp_server(
            payload,
            current_user.id,
            existing_name=server_id,
        )
    }


@router.patch("/mcp/{server_id}")
async def toggle_mcp_server(
    server_id: str,
    payload: MCPServerToggle,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    from src.infra.mcp.storage import MCPStorage

    storage = MCPStorage()
    existing = await storage.get_user_server(server_id, current_user.id)
    if not existing:
        raise HTTPException(status_code=404, detail="MCP server not found.")
    await storage.update_user_server(
        server_id,
        MCPServerUpdate(enabled=payload.enabled),
        current_user.id,
    )
    return {"servers": await _list_runtime_mcp_servers(current_user.id)}


@router.delete("/mcp/{server_id}")
async def delete_mcp_server(
    server_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    from src.infra.mcp.storage import MCPStorage

    await MCPStorage().delete_user_server(server_id, current_user.id)
    get_user_settings_service().delete_mcp_server_by_name(current_user.id, server_id)
    get_user_settings_service().delete_mcp_server(current_user.id, server_id)
    await _refresh_current_sandbox_mcp(current_user.id)
    return {"servers": await _list_runtime_mcp_servers(current_user.id)}


@router.get("/skills")
async def list_skills(current_user: UserRecord = Depends(require_current_user)) -> dict:
    _, warnings = await _ensure_settings_skills_synced(current_user.id)
    return {
        "skills": get_user_settings_service().public_view(current_user.id)["skills"],
        "warnings": warnings,
    }


@router.post("/skills")
async def import_skill(
    name: str = Form(...),
    description: str = Form(default=""),
    enabled: bool = Form(default=True),
    content: str = Form(default=""),
    file: UploadFile | None = File(default=None),
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    filename = file.filename if file else "SKILL.md"
    if file is not None:
        raw = await file.read()
        content = raw.decode("utf-8", errors="ignore")
    if not content.strip():
        raise HTTPException(status_code=400, detail="Skill content or file is required.")
    payload = SkillImport(
        name=name,
        description=description,
        content=content,
        filename=filename or "SKILL.md",
        enabled=enabled,
        files={filename or "SKILL.md": content},
    )
    skills = get_user_settings_service().import_skill(current_user.id, payload)
    synced = next((item for item in skills if item.get("name") == payload.name), None)
    await _sync_settings_skill_to_skill_store(current_user.id, synced or {})
    await _sync_disabled_skills_metadata(current_user.id, skills)
    return {"skills": skills}


@router.post("/skills/preview-zip")
async def preview_skill_zip(
    file: UploadFile = File(...),
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    del current_user
    raw = await file.read()
    fallback = _sanitize_skill_name((file.filename or "skill").rsplit(".", 1)[0])
    skills = _read_zip_skills(raw, fallback_name=fallback)
    return {
        "skill_count": len(skills),
        "skills": [
            {
                "name": item["name"],
                "description": item["description"],
                "file_count": item["file_count"],
                "files": sorted(item["files"].keys()),
                "tags": item.get("tags", []),
                "path": item.get("path", ""),
            }
            for item in skills
        ],
    }


@router.post("/skills/import-zip")
async def import_skill_zip(
    file: UploadFile = File(...),
    enabled: bool = Form(default=True),
    skill_names: str = Form(default=""),
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    raw = await file.read()
    fallback = _sanitize_skill_name((file.filename or "skill").rsplit(".", 1)[0])
    parsed = _read_zip_skills(raw, fallback_name=fallback)
    selected_names = _parse_skill_names(skill_names)
    if selected_names is not None:
        parsed = [item for item in parsed if item["name"] in selected_names]
    if not parsed:
        raise HTTPException(status_code=400, detail="No selected skills found in ZIP.")

    from src.infra.skill.storage import SkillStorage
    from src.infra.skill.types import InstalledFrom

    settings_service = get_user_settings_service()
    storage = SkillStorage()
    skills: list[dict[str, Any]] = []
    for item in parsed:
        skill_md = item["files"].get("SKILL.md") or item["files"].get("skill.md") or ""
        payload = SkillImport(
            name=item["name"],
            description=item["description"],
            content=skill_md,
            filename="SKILL.md",
            enabled=enabled,
            files=item["files"],
        )
        skills = settings_service.import_skill(current_user.id, payload)
        await storage.create_user_skill(
            skill_name=item["name"],
            files=item["files"],
            user_id=current_user.id,
            installed_from=InstalledFrom.MANUAL,
            enabled=enabled,
        )
    await _sync_disabled_skills_metadata(current_user.id, skills)
    return {"skills": skills, "imported": [item["name"] for item in parsed]}


async def _fetch_github_zip(repo_url: str, branch: str) -> bytes:
    import httpx

    owner, repo = _parse_github_repo(repo_url)
    selected_branch = (branch or "main").strip() or "main"
    candidates = [
        f"https://codeload.github.com/{owner}/{repo}/zip/refs/heads/{selected_branch}",
    ]
    if selected_branch != "master":
        candidates.append(f"https://codeload.github.com/{owner}/{repo}/zip/refs/heads/master")
    if selected_branch != "main":
        candidates.append(f"https://codeload.github.com/{owner}/{repo}/zip/refs/heads/main")
    last_error = ""
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
        for url in candidates:
            response = await client.get(url)
            if response.status_code == 200 and response.content:
                return response.content
            last_error = f"HTTP {response.status_code} from {url}"
    raise HTTPException(status_code=400, detail=f"Failed to fetch GitHub ZIP: {last_error}")


GITHUB_CONTENTS_API = "https://api.github.com/repos/{owner}/{repo}/contents/{path}?ref={branch}"
GITHUB_RAW_URL = "https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"
GITHUB_SKILL_SCAN_MAX_DEPTH = 5
GITHUB_SKILL_MAX_FILES = 200


async def _fetch_github_dir(owner: str, repo: str, branch: str, path: str = "") -> list[dict[str, Any]]:
    import httpx

    encoded_path = quote(path.strip("/"), safe="/")
    url = GITHUB_CONTENTS_API.format(owner=owner, repo=repo, path=encoded_path, branch=quote(branch, safe=""))
    headers = {"Accept": "application/vnd.github+json"}
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        response = await client.get(url, headers=headers)
    if response.status_code != 200:
        raise HTTPException(status_code=response.status_code, detail=f"GitHub API error: HTTP {response.status_code}")
    payload = response.json()
    if isinstance(payload, dict):
        payload = [payload]
    return [item for item in payload if isinstance(item, dict)]


async def _fetch_github_text_file(owner: str, repo: str, branch: str, path: str) -> str | None:
    import httpx

    encoded_path = quote(path.strip("/"), safe="/")
    url = GITHUB_RAW_URL.format(owner=owner, repo=repo, branch=quote(branch, safe=""), path=encoded_path)
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        response = await client.get(url)
    if response.status_code != 200:
        return None
    try:
        return response.content.decode("utf-8")
    except UnicodeDecodeError:
        return None


async def _scan_github_skills(
    owner: str,
    repo: str,
    branch: str,
    path: str = "",
    *,
    depth: int = 0,
) -> list[dict[str, Any]]:
    contents = await _fetch_github_dir(owner, repo, branch, path)
    skills: list[dict[str, Any]] = []
    subdirs: list[str] = []

    for item in contents:
        item_type = item.get("type")
        item_name = str(item.get("name") or "")
        item_path = str(item.get("path") or "")
        if item_type == "file" and item_name.lower() == "skill.md":
            skill_md = await _fetch_github_text_file(owner, repo, branch, item_path)
            if skill_md:
                root = item_path.rsplit("/", 1)[0] if "/" in item_path else ""
                fallback = root.rsplit("/", 1)[-1] if root else repo
                name, description, tags = _parse_skill_meta(skill_md, fallback)
                skills.append(
                    {
                        "name": name,
                        "description": description,
                        "tags": tags,
                        "path": root,
                        "files": {"SKILL.md": skill_md},
                        "file_count": 1,
                    }
                )
        elif item_type == "dir" and item_name not in {".git", "__MACOSX"}:
            subdirs.append(item_path)

    if depth < GITHUB_SKILL_SCAN_MAX_DEPTH:
        for subdir in subdirs:
            skills.extend(
                await _scan_github_skills(owner, repo, branch, subdir, depth=depth + 1)
            )
    return skills


async def _fetch_github_skill_files(
    owner: str,
    repo: str,
    branch: str,
    root_path: str,
    *,
    depth: int = 0,
) -> dict[str, str]:
    if depth > GITHUB_SKILL_SCAN_MAX_DEPTH:
        return {}
    files: dict[str, str] = {}
    contents = await _fetch_github_dir(owner, repo, branch, root_path)
    for item in contents:
        if len(files) >= GITHUB_SKILL_MAX_FILES:
            break
        item_type = item.get("type")
        item_name = str(item.get("name") or "")
        item_path = str(item.get("path") or "")
        if item_type == "file":
            text = await _fetch_github_text_file(owner, repo, branch, item_path)
            if text is None:
                continue
            prefix = f"{root_path.strip('/')}/" if root_path.strip("/") else ""
            rel_path = item_path.removeprefix(prefix)
            if rel_path:
                files[_normalize_skill_file_path(rel_path)] = text
        elif item_type == "dir" and item_name not in {".git", "__MACOSX"}:
            files.update(
                await _fetch_github_skill_files(
                    owner,
                    repo,
                    branch,
                    item_path,
                    depth=depth + 1,
                )
            )
    return files


async def _preview_github_skills_localagent_style(repo_url: str, branch: str) -> tuple[str, list[dict[str, Any]]]:
    owner, repo = _parse_github_repo(repo_url)
    try:
        skills = await _scan_github_skills(owner, repo, branch)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to scan GitHub skills: {exc}") from exc
    if not skills:
        raise HTTPException(status_code=404, detail="No skills found in repository.")
    return f"{owner}/{repo}", skills


@router.post("/skills/preview-github")
async def preview_github_skills(
    payload: dict[str, Any],
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    del current_user
    repo_url = str(payload.get("repo_url") or payload.get("url") or "").strip()
    branch = str(payload.get("branch") or "main").strip() or "main"
    if not repo_url:
        raise HTTPException(status_code=400, detail="repo_url is required.")
    owner, repo = _parse_github_repo(repo_url)
    try:
        repo_label, skills = await _preview_github_skills_localagent_style(repo_url, branch)
    except HTTPException as exc:
        if exc.status_code not in {403, 404}:
            raise
        raw = await _fetch_github_zip(repo_url, branch)
        skills = _read_zip_skills(raw, fallback_name=repo)
        repo_label = f"{owner}/{repo}"
    return {
        "repo": repo_label,
        "skill_count": len(skills),
        "skills": [
            {
                "name": item["name"],
                "description": item["description"],
                "file_count": item["file_count"],
                "files": sorted(item["files"].keys()),
                "path": item.get("path", ""),
                "tags": item.get("tags", []),
            }
            for item in skills
        ],
    }


@router.post("/skills/install-github")
async def install_github_skills(
    payload: dict[str, Any],
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    repo_url = str(payload.get("repo_url") or payload.get("url") or "").strip()
    branch = str(payload.get("branch") or "main").strip() or "main"
    selected_names = _parse_skill_names(payload.get("skill_names"))
    enabled = bool(payload.get("enabled", True))
    if not repo_url:
        raise HTTPException(status_code=400, detail="repo_url is required.")

    owner, repo = _parse_github_repo(repo_url)
    parsed: list[dict[str, Any]]
    try:
        _, parsed = await _preview_github_skills_localagent_style(repo_url, branch)
        if selected_names is not None:
            parsed = [item for item in parsed if item["name"] in selected_names]
        for item in parsed:
            if item.get("files") and len(item.get("files") or {}) > 1:
                continue
            item["files"] = await _fetch_github_skill_files(
                owner,
                repo,
                branch,
                str(item.get("path") or ""),
            )
            item["file_count"] = len(item["files"])
    except HTTPException as exc:
        if exc.status_code not in {403, 404}:
            logger.warning("GitHub Contents API install failed; falling back to ZIP: %s", exc.detail)
        raw = await _fetch_github_zip(repo_url, branch)
        parsed = _read_zip_skills(raw, fallback_name=repo)
    except Exception as exc:
        logger.warning("GitHub Contents API install failed; falling back to ZIP: %s", exc)
        raw = await _fetch_github_zip(repo_url, branch)
        parsed = _read_zip_skills(raw, fallback_name=repo)
    if selected_names is not None:
        parsed = [item for item in parsed if item["name"] in selected_names]
    if not parsed:
        raise HTTPException(status_code=400, detail="No selected skills found in GitHub repo.")

    from src.infra.skill.storage import SkillStorage
    from src.infra.skill.types import InstalledFrom

    settings_service = get_user_settings_service()
    storage = SkillStorage()
    skills: list[dict[str, Any]] = []
    imported: list[str] = []
    errors: list[str] = []
    for item in parsed:
        skill_md = item["files"].get("SKILL.md") or item["files"].get("skill.md") or ""
        try:
            skills = settings_service.import_skill(
                current_user.id,
                SkillImport(
                    name=item["name"],
                    description=item["description"],
                    content=skill_md,
                    filename="SKILL.md",
                    enabled=enabled,
                    files=item["files"],
                ),
            )
            await storage.create_user_skill(
                skill_name=item["name"],
                files=item["files"],
                user_id=current_user.id,
                installed_from=InstalledFrom.MANUAL,
                enabled=enabled,
            )
            imported.append(item["name"])
        except ValueError as exc:
            errors.append(f"{item['name']}: {exc}")
        except Exception as exc:
            logger.warning("Failed to install GitHub skill %s: %s", item.get("name"), exc)
            errors.append(f"{item['name']}: {exc}")
    if not imported:
        raise HTTPException(
            status_code=400,
            detail="; ".join(errors) or "No selected skills were installed.",
        )
    await _sync_disabled_skills_metadata(current_user.id, skills)
    return {"skills": skills, "imported": imported, "errors": errors}


@router.get("/skills/marketplace")
async def list_skill_marketplace(
    search: str = "",
    current_user: UserRecord = Depends(require_current_user),
    token=Depends(get_current_user_required),
) -> dict:
    from src.infra.skill.marketplace import MarketplaceStorage

    storage = MarketplaceStorage()
    items = await storage.list_marketplace_skills(
        search=search.strip() or None,
        include_inactive="marketplace:admin" in set(token.permissions),
        viewer_id=current_user.id,
        limit=50,
    )
    return {"skills": [item.model_dump() for item in items]}


@router.get("/skills/marketplace/{skill_name}")
async def get_marketplace_skill(
    skill_name: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    from src.infra.skill.marketplace import MarketplaceStorage

    storage = MarketplaceStorage()
    skill = await storage.get_marketplace_skill_response(skill_name, viewer_id=current_user.id)
    if skill is None:
        raise HTTPException(status_code=404, detail="Marketplace Skill not found.")
    files = await storage.get_marketplace_files(skill_name)
    return {
        "skill": skill.model_dump(),
        "files": files,
        "file_paths": sorted(files.keys()),
    }


@router.post("/skills/marketplace/{skill_name}/install")
async def install_marketplace_skill(
    skill_name: str,
    payload: dict[str, Any],
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    from src.infra.skill.marketplace import MarketplaceStorage
    from src.infra.skill.storage import SkillStorage
    from src.infra.skill.types import InstalledFrom

    marketplace = MarketplaceStorage()
    skill = await marketplace.get_marketplace_skill_response(skill_name, viewer_id=current_user.id)
    if skill is None:
        raise HTTPException(status_code=404, detail="Marketplace Skill not found.")
    files = await marketplace.get_marketplace_files(skill_name)
    if not files:
        raise HTTPException(status_code=400, detail="Marketplace Skill has no files.")

    enabled = bool(payload.get("enabled", True))
    skill_md = files.get("SKILL.md") or files.get("skill.md") or ""
    settings_service = get_user_settings_service()
    skills = settings_service.import_skill(
        current_user.id,
        SkillImport(
            name=skill.skill_name,
            description=skill.description or _extract_skill_description(skill_md),
            content=skill_md,
            filename="SKILL.md",
            enabled=enabled,
            files=files,
        ),
    )
    await SkillStorage().create_user_skill(
        skill_name=skill.skill_name,
        files=files,
        user_id=current_user.id,
        installed_from=InstalledFrom.MARKETPLACE,
        enabled=enabled,
    )
    await _sync_disabled_skills_metadata(current_user.id, skills)
    return {"skills": skills, "installed": skill.skill_name}


@router.post("/skills/marketplace/publish")
async def publish_skill_to_marketplace(
    payload: MarketplacePublishRequest,
    user=Depends(require_permissions("marketplace:publish")),
) -> dict:
    from src.infra.skill.marketplace import MarketplaceStorage
    from src.infra.skill.storage import SkillStorage
    from src.infra.skill.types import MarketplaceSkillCreate

    source_name = payload.source_skill_name.strip()
    marketplace_name = payload.marketplace_name.strip()
    files = await SkillStorage().get_skill_files(source_name, user.sub)
    if not files:
        raise HTTPException(status_code=404, detail="Source Skill not found or has no files.")

    marketplace = MarketplaceStorage()
    if await marketplace.get_marketplace_skill(marketplace_name):
        raise HTTPException(status_code=409, detail="Marketplace Skill name already exists.")
    try:
        await marketplace.create_marketplace_skill(
            MarketplaceSkillCreate(
                skill_name=marketplace_name,
                description=payload.description.strip(),
                tags=[str(tag).strip() for tag in payload.tags if str(tag).strip()],
                version=payload.version.strip() or "1.0.0",
            ),
            user.sub,
        )
        await marketplace.sync_marketplace_files(marketplace_name, files)
    except Exception as exc:
        await marketplace.delete_marketplace_skill(marketplace_name)
        raise HTTPException(status_code=400, detail=f"Publish failed: {exc}") from exc
    return {"published": marketplace_name}


@router.patch("/skills/marketplace/{skill_name}")
async def update_marketplace_skill_status(
    skill_name: str,
    payload: MarketplaceActiveUpdate,
    user=Depends(require_permissions("marketplace:admin")),
) -> dict:
    from src.infra.skill.marketplace import MarketplaceStorage

    skill = await MarketplaceStorage().set_marketplace_active(skill_name, payload.is_active)
    if skill is None:
        raise HTTPException(status_code=404, detail="Marketplace Skill not found.")
    return {"skill": skill.model_dump()}


@router.delete("/skills/marketplace/{skill_name}")
async def delete_marketplace_skill(
    skill_name: str,
    user=Depends(get_current_user_required),
) -> dict[str, str]:
    marketplace = await _require_marketplace_owner_or_admin(skill_name, user)
    if not await marketplace.delete_marketplace_skill(skill_name):
        raise HTTPException(status_code=404, detail="Marketplace Skill not found.")
    return {"deleted": skill_name}


@router.get("/skills/{skill_id}")
async def get_skill(
    skill_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    skill = get_user_settings_service().get_skill(current_user.id, skill_id)
    if skill is None:
        raise HTTPException(status_code=404, detail="Skill not found.")
    files = await _load_skill_files(current_user.id, skill)
    return {"skill": _skill_list_payload(skill, files)}


@router.get("/skills/{skill_id}/files")
async def get_skill_files(
    skill_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    skill = get_user_settings_service().get_skill(current_user.id, skill_id)
    if skill is None:
        raise HTTPException(status_code=404, detail="Skill not found.")
    files = await _load_skill_files(current_user.id, skill)
    return {
        "skill": _skill_list_payload(skill, files),
        "files": files,
        "file_paths": sorted(files.keys()),
    }


@router.put("/skills/{skill_id}/files/{file_path:path}")
async def upsert_skill_file(
    skill_id: str,
    file_path: str,
    payload: dict[str, Any],
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    from src.infra.skill.storage import SkillStorage

    normalized_path = _normalize_skill_file_path(file_path)
    content = str(payload.get("content") or "")
    settings_service = get_user_settings_service()
    skill = settings_service.get_skill(current_user.id, skill_id)
    if skill is None:
        raise HTTPException(status_code=404, detail="Skill not found.")
    skill_name = str(skill.get("name") or "").strip()
    if not skill_name:
        raise HTTPException(status_code=400, detail="Skill name is empty.")

    storage = SkillStorage()
    await storage.set_skill_file(skill_name, normalized_path, content, current_user.id)
    await storage.invalidate_user_cache(current_user.id)
    files = await storage.get_skill_files(skill_name, current_user.id)
    primary = files.get("SKILL.md") or files.get("skill.md") or content
    updated_skills = settings_service.update_skill(
        current_user.id,
        skill_id,
        SkillUpdate(
            name=skill_name,
            description=str(skill.get("description") or _extract_skill_description(primary)),
            content=primary,
            filename="SKILL.md",
            enabled=bool(skill.get("enabled", True)),
            files=files,
        ),
    )
    await _sync_disabled_skills_metadata(current_user.id, updated_skills)
    updated = settings_service.get_skill(current_user.id, skill_id) or skill
    return {"skill": _skill_list_payload(updated, files), "saved": normalized_path}


@router.delete("/skills/{skill_id}/files/{file_path:path}")
async def delete_skill_file(
    skill_id: str,
    file_path: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    from src.infra.skill.storage import SkillStorage

    normalized_path = _normalize_skill_file_path(file_path)
    if normalized_path.lower() == "skill.md":
        raise HTTPException(status_code=400, detail="SKILL.md is required and cannot be deleted.")
    settings_service = get_user_settings_service()
    skill = settings_service.get_skill(current_user.id, skill_id)
    if skill is None:
        raise HTTPException(status_code=404, detail="Skill not found.")
    skill_name = str(skill.get("name") or "").strip()
    storage = SkillStorage()
    await storage.delete_skill_file(skill_name, normalized_path, current_user.id)
    await storage.invalidate_user_cache(current_user.id)
    files = await storage.get_skill_files(skill_name, current_user.id)
    primary = files.get("SKILL.md") or files.get("skill.md") or ""
    updated_skills = settings_service.update_skill(
        current_user.id,
        skill_id,
        SkillUpdate(
            name=skill_name,
            description=str(skill.get("description") or _extract_skill_description(primary)),
            content=primary,
            filename="SKILL.md",
            enabled=bool(skill.get("enabled", True)),
            files=files,
        ),
    )
    await _sync_disabled_skills_metadata(current_user.id, updated_skills)
    updated = settings_service.get_skill(current_user.id, skill_id) or skill
    return {"skill": _skill_list_payload(updated, files), "deleted": normalized_path}


@router.put("/skills/{skill_id}")
async def update_skill(
    skill_id: str,
    payload: SkillUpdate,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    try:
        old_skill = get_user_settings_service().get_skill(current_user.id, skill_id)
        skills = get_user_settings_service().update_skill(current_user.id, skill_id, payload)
    except ValueError as exc:
        status_code = 409 if "already exists" in str(exc) else 404
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    updated = next((item for item in skills if item.get("id") == skill_id), None)
    if old_skill and updated and old_skill.get("name") != updated.get("name"):
        await _delete_settings_skill_from_skill_store(current_user.id, old_skill)
    await _sync_settings_skill_to_skill_store(current_user.id, updated or {})
    await _sync_disabled_skills_metadata(current_user.id, skills)
    return {"skills": skills}


@router.patch("/skills/{skill_id}")
async def toggle_skill(
    skill_id: str,
    payload: SkillToggle,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    skills = get_user_settings_service().set_skill_enabled(
        current_user.id,
        skill_id,
        payload.enabled,
    )
    toggled = next((item for item in skills if item.get("id") == skill_id), None)
    await _sync_settings_skill_to_skill_store(current_user.id, toggled or {})
    await _sync_disabled_skills_metadata(current_user.id, skills)
    return {"skills": skills}


@router.delete("/skills/{skill_id}")
async def delete_skill(
    skill_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    old_skill = get_user_settings_service().get_skill(current_user.id, skill_id)
    skills = get_user_settings_service().delete_skill(current_user.id, skill_id)
    await _delete_settings_skill_from_skill_store(current_user.id, old_skill)
    await _sync_disabled_skills_metadata(current_user.id, skills)
    return {"skills": skills}


@router.post("/sandbox/reset")
async def reset_sandbox(current_user: UserRecord = Depends(require_current_user)) -> dict:
    from src.infra.sandbox.session_manager import get_session_sandbox_manager

    result = await get_session_sandbox_manager().reset(current_user.id)
    return {"sandbox": result}

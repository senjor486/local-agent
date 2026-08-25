from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

from src.infra.storage.local_mongo import get_local_mongo_store
from src.kernel.config import settings


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _infer_supports_vision(model: str, explicit: bool | None = None) -> bool:
    if explicit is not None:
        return bool(explicit)
    normalized = model.lower().replace("_", "-")
    vision_markers = (
        "vision",
        "vl",
        "omni",
        "gpt-4o",
        "gpt-4.1",
        "gpt-5",
        "claude-3",
        "claude-4",
        "gemini",
        "qwen-vl",
        "qvq",
        "glm-4v",
    )
    return any(marker in normalized for marker in vision_markers)


class UserRuntimeSettings(BaseModel):
    llm_api_base: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    active_llm_profile_id: str = ""
    llm_profiles: list[dict[str, Any]] = Field(default_factory=list)
    mcp_enabled: bool = False
    mcp_config: dict[str, Any] = Field(default_factory=dict)
    mcp_servers: list[dict[str, Any]] = Field(default_factory=list)
    skills_enabled: bool = True
    enabled_skills: list[str] = Field(default_factory=list)
    skills: list[dict[str, Any]] = Field(default_factory=list)
    updated_at: str | None = None

    def effective_llm_api_base(self) -> str:
        profile = self.active_llm_profile()
        if profile:
            return str(profile.get("api_base") or "").strip() or settings.LOCAL_LLM_API_BASE
        return self.llm_api_base.strip() or settings.LOCAL_LLM_API_BASE

    def effective_llm_api_key(self) -> str:
        profile = self.active_llm_profile()
        if profile:
            return str(profile.get("api_key") or "").strip() or settings.LOCAL_LLM_API_KEY
        return self.llm_api_key.strip() or settings.LOCAL_LLM_API_KEY

    def effective_llm_model(self) -> str:
        profile = self.active_llm_profile()
        if profile:
            return str(profile.get("model") or "").strip() or settings.LOCAL_LLM_MODEL
        return self.llm_model.strip() or settings.LOCAL_LLM_MODEL

    def active_llm_profile(self) -> dict[str, Any] | None:
        enabled = [item for item in self.llm_profiles if item.get("enabled", True)]
        if not enabled:
            return None
        for item in enabled:
            if item.get("id") == self.active_llm_profile_id:
                return item
        return enabled[0]

    def enabled_skill_items(self) -> list[dict[str, Any]]:
        if not self.skills_enabled:
            return []
        enabled_names = set(self.enabled_skills)
        return [
            skill
            for skill in self.skills
            if skill.get("enabled", True)
            and (not enabled_names or skill.get("name") in enabled_names)
        ]


class UserRuntimeSettingsUpdate(BaseModel):
    llm_api_base: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    mcp_enabled: bool = False
    mcp_config: dict[str, Any] = Field(default_factory=dict)
    skills_enabled: bool = True
    enabled_skills: list[str] = Field(default_factory=list)


class LLMProfileCreate(BaseModel):
    name: str
    api_base: str
    api_key: str = ""
    model: str
    enabled: bool = True
    supports_vision: bool | None = None
    image_url_to_base64: bool = False

    @field_validator("name", "api_base", "model")
    @classmethod
    def _validate_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("This field is required.")
        return cleaned


class LLMProfileToggle(BaseModel):
    enabled: bool


class LLMProfileActivate(BaseModel):
    active: bool = True


class MCPServerCreate(BaseModel):
    name: str
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    env_keys: list[str] = Field(default_factory=list)
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    transport: str = "streamable_http"
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("MCP server name is required.")
        return cleaned

    @model_validator(mode="after")
    def _normalize_transport(self) -> "MCPServerCreate":
        value = (self.transport or "").replace("-", "_").lower()
        aliases = {
            "streamablehttp": "streamable_http",
            "streamable_http": "streamable_http",
            "http": "streamable_http",
            "url": "streamable_http",
            "sse": "sse",
            "sandbox": "sandbox",
            "stdio": "sandbox",
        }
        self.transport = aliases.get(value, "streamable_http" if self.url else "sandbox")
        return self


class MCPServerToggle(BaseModel):
    enabled: bool


class SkillImport(BaseModel):
    name: str
    description: str = ""
    content: str
    filename: str = "SKILL.md"
    enabled: bool = True
    files: dict[str, str] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Skill name is required.")
        return cleaned


class SkillToggle(BaseModel):
    enabled: bool


class SkillUpdate(BaseModel):
    name: str
    description: str = ""
    content: str = ""
    filename: str = "SKILL.md"
    enabled: bool = True
    files: dict[str, str] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Skill name is required.")
        return cleaned


class UserSettingsService:
    def __init__(self) -> None:
        self.store = get_local_mongo_store()

    @property
    def collection(self):
        return self.store.collection("local_user_settings")

    def get(self, user_id: str) -> UserRuntimeSettings:
        row = self.collection.find_one({"user_id": user_id})
        if not row:
            return UserRuntimeSettings()
        row.pop("_id", None)
        return UserRuntimeSettings(**{key: value for key, value in row.items() if key != "user_id"})

    def save(self, user_id: str, payload: UserRuntimeSettingsUpdate) -> UserRuntimeSettings:
        existing = self.get(user_id)
        update = {
            "user_id": user_id,
            "llm_api_base": payload.llm_api_base.strip(),
            "llm_api_key": payload.llm_api_key.strip() or existing.llm_api_key,
            "llm_model": payload.llm_model.strip(),
            "active_llm_profile_id": existing.active_llm_profile_id,
            "llm_profiles": existing.llm_profiles,
            "mcp_enabled": payload.mcp_enabled,
            "mcp_config": payload.mcp_config,
            "mcp_servers": existing.mcp_servers,
            "skills_enabled": payload.skills_enabled,
            "enabled_skills": payload.enabled_skills,
            "skills": existing.skills,
            "updated_at": _utc_now(),
        }
        self.collection.update_one({"user_id": user_id}, {"$set": update}, upsert=True)
        return self.get(user_id)

    def _write_full(self, user_id: str, config: UserRuntimeSettings) -> UserRuntimeSettings:
        doc = config.model_dump()
        doc["user_id"] = user_id
        doc["updated_at"] = _utc_now()
        self.collection.update_one({"user_id": user_id}, {"$set": doc}, upsert=True)
        return self.get(user_id)

    def list_mcp_servers(self, user_id: str) -> list[dict[str, Any]]:
        return self.get(user_id).mcp_servers

    def list_llm_profiles(self, user_id: str) -> list[dict[str, Any]]:
        config = self.get(user_id)
        return [
            self._public_llm_profile(item, config.active_llm_profile_id)
            for item in config.llm_profiles
        ]

    def add_llm_profile(self, user_id: str, payload: LLMProfileCreate) -> list[dict[str, Any]]:
        config = self.get(user_id)
        profile = {
            "id": uuid4().hex,
            "name": payload.name.strip(),
            "api_base": payload.api_base.strip().rstrip("/"),
            "api_key": payload.api_key.strip(),
            "model": payload.model.strip(),
            "enabled": payload.enabled,
            "supports_vision": _infer_supports_vision(payload.model, payload.supports_vision),
            "image_url_to_base64": bool(payload.image_url_to_base64),
            "created_at": _utc_now(),
        }
        config.llm_profiles.append(profile)
        if profile["enabled"] and not config.active_llm_profile_id:
            config.active_llm_profile_id = profile["id"]
        self._write_full(user_id, config)
        return self.list_llm_profiles(user_id)

    def set_llm_profile_enabled(self, user_id: str, profile_id: str, enabled: bool) -> list[dict[str, Any]]:
        config = self.get(user_id)
        for profile in config.llm_profiles:
            if profile.get("id") == profile_id:
                profile["enabled"] = enabled
                break
        if not any(item.get("id") == config.active_llm_profile_id and item.get("enabled", True) for item in config.llm_profiles):
            next_enabled = next((item for item in config.llm_profiles if item.get("enabled", True)), None)
            config.active_llm_profile_id = str(next_enabled.get("id") or "") if next_enabled else ""
        self._write_full(user_id, config)
        return self.list_llm_profiles(user_id)

    def activate_llm_profile(self, user_id: str, profile_id: str) -> list[dict[str, Any]]:
        config = self.get(user_id)
        for profile in config.llm_profiles:
            if profile.get("id") == profile_id:
                profile["enabled"] = True
                config.active_llm_profile_id = profile_id
                break
        self._write_full(user_id, config)
        return self.list_llm_profiles(user_id)

    def delete_llm_profile(self, user_id: str, profile_id: str) -> list[dict[str, Any]]:
        config = self.get(user_id)
        config.llm_profiles = [item for item in config.llm_profiles if item.get("id") != profile_id]
        if config.active_llm_profile_id == profile_id:
            next_enabled = next((item for item in config.llm_profiles if item.get("enabled", True)), None)
            config.active_llm_profile_id = str(next_enabled.get("id") or "") if next_enabled else ""
        self._write_full(user_id, config)
        return self.list_llm_profiles(user_id)

    def add_mcp_server(self, user_id: str, payload: MCPServerCreate) -> list[dict[str, Any]]:
        config = self.get(user_id)
        server = {
            "id": uuid4().hex,
            "name": payload.name,
            "command": payload.command,
            "args": payload.args,
            "env": payload.env,
            "url": payload.url,
            "headers": payload.headers,
            "transport": payload.transport,
            "enabled": payload.enabled,
            "created_at": _utc_now(),
        }
        config.mcp_servers.append(server)
        config.mcp_enabled = any(item.get("enabled", True) for item in config.mcp_servers)
        self._write_full(user_id, config)
        return self.list_mcp_servers(user_id)

    def read_skill_file(self, user_id: str, path: str) -> str:
        normalized = path.strip()
        prefix = "/skills/"
        suffix = "/SKILL.md"
        if not normalized.startswith(prefix) or not normalized.endswith(suffix):
            raise ValueError("Skill path must look like /skills/{name}/SKILL.md")
        skill_name = normalized[len(prefix) : -len(suffix)]
        for skill in self.get(user_id).enabled_skill_items():
            if skill.get("name") == skill_name:
                return str(skill.get("content") or "")
        raise ValueError(f"Skill not found or disabled: {skill_name}")

    def set_mcp_server_enabled(self, user_id: str, server_id: str, enabled: bool) -> list[dict[str, Any]]:
        config = self.get(user_id)
        for server in config.mcp_servers:
            if server.get("id") == server_id:
                server["enabled"] = enabled
                break
        config.mcp_enabled = any(item.get("enabled", True) for item in config.mcp_servers)
        self._write_full(user_id, config)
        return self.list_mcp_servers(user_id)

    def delete_mcp_server(self, user_id: str, server_id: str) -> list[dict[str, Any]]:
        config = self.get(user_id)
        config.mcp_servers = [item for item in config.mcp_servers if item.get("id") != server_id]
        config.mcp_enabled = any(item.get("enabled", True) for item in config.mcp_servers)
        self._write_full(user_id, config)
        return self.list_mcp_servers(user_id)

    def delete_mcp_server_by_name(self, user_id: str, server_name: str) -> list[dict[str, Any]]:
        config = self.get(user_id)
        config.mcp_servers = [
            item
            for item in config.mcp_servers
            if str(item.get("name") or "").strip() != server_name
        ]
        config.mcp_enabled = any(item.get("enabled", True) for item in config.mcp_servers)
        self._write_full(user_id, config)
        return self.list_mcp_servers(user_id)

    def list_skills(self, user_id: str) -> list[dict[str, Any]]:
        return self.get(user_id).skills

    def import_skill(self, user_id: str, payload: SkillImport) -> list[dict[str, Any]]:
        config = self.get(user_id)
        skill_name = payload.name.strip()
        filename = payload.filename.strip() or "SKILL.md"
        files = dict(payload.files or {})
        if not files:
            files[filename] = payload.content
        content = files.get("SKILL.md") or files.get("skill.md") or payload.content
        skill = {
            "id": uuid4().hex,
            "name": skill_name,
            "description": payload.description.strip(),
            "filename": filename,
            "content": content,
            "files": files,
            "enabled": payload.enabled,
            "created_at": _utc_now(),
        }
        config.skills = [item for item in config.skills if item.get("name") != skill_name]
        config.skills.append(skill)
        config.enabled_skills = [item["name"] for item in config.skills if item.get("enabled", True)]
        config.skills_enabled = bool(config.enabled_skills)
        self._write_full(user_id, config)
        return self.list_skills(user_id)

    def set_skill_enabled(self, user_id: str, skill_id: str, enabled: bool) -> list[dict[str, Any]]:
        config = self.get(user_id)
        for skill in config.skills:
            if skill.get("id") == skill_id:
                skill["enabled"] = enabled
                break
        config.enabled_skills = [item["name"] for item in config.skills if item.get("enabled", True)]
        config.skills_enabled = bool(config.enabled_skills)
        self._write_full(user_id, config)
        return self.list_skills(user_id)

    def get_skill(self, user_id: str, skill_id: str) -> dict[str, Any] | None:
        for skill in self.get(user_id).skills:
            if skill.get("id") == skill_id:
                return skill
        return None

    def update_skill(self, user_id: str, skill_id: str, payload: SkillUpdate) -> list[dict[str, Any]]:
        config = self.get(user_id)
        target_index = next(
            (index for index, item in enumerate(config.skills) if item.get("id") == skill_id),
            None,
        )
        if target_index is None:
            raise ValueError("Skill not found.")

        old_skill = config.skills[target_index]
        skill_name = payload.name.strip()
        if any(
            index != target_index and item.get("name") == skill_name
            for index, item in enumerate(config.skills)
        ):
            raise ValueError(f"Skill already exists: {skill_name}")
        filename = payload.filename.strip() or old_skill.get("filename") or "SKILL.md"
        files = dict(old_skill.get("files") or {})
        if payload.files:
            files = dict(payload.files)
        elif payload.content:
            files[filename] = payload.content

        updated = {
            **old_skill,
            "name": skill_name,
            "description": payload.description.strip(),
            "filename": filename,
            "content": payload.content,
            "files": files,
            "enabled": payload.enabled,
            "updated_at": _utc_now(),
        }
        if files:
            updated["content"] = (
                files.get("SKILL.md")
                or files.get("skill.md")
                or payload.content
            )

        config.skills = [
            item
            for index, item in enumerate(config.skills)
            if index != target_index
        ]
        config.skills.append(updated)
        config.enabled_skills = [item["name"] for item in config.skills if item.get("enabled", True)]
        config.skills_enabled = bool(config.enabled_skills)
        self._write_full(user_id, config)
        return self.list_skills(user_id)

    def delete_skill(self, user_id: str, skill_id: str) -> list[dict[str, Any]]:
        config = self.get(user_id)
        config.skills = [item for item in config.skills if item.get("id") != skill_id]
        config.enabled_skills = [item["name"] for item in config.skills if item.get("enabled", True)]
        config.skills_enabled = bool(config.enabled_skills)
        self._write_full(user_id, config)
        return self.list_skills(user_id)

    def build_skills_prompt(
        self,
        user_id: str,
        *,
        enabled_skills: list[str] | None = None,
    ) -> str:
        """Build LocalAgent-style progressive-disclosure skills prompt."""
        skills = self.get(user_id).enabled_skill_items()
        if enabled_skills is not None:
            allowed = set(enabled_skills)
            skills = [skill for skill in skills if skill.get("name") in allowed]
        if not skills:
            return ""

        lines = [
            "## Skills System",
            "",
            "**Skills Location**: `/skills/`",
            "",
            "**Available Skills:**",
            "",
        ]
        for skill in skills:
            name = str(skill.get("name") or "unnamed")
            description = str(skill.get("description") or "No description.")
            lines.append(f"- **{name}**: {description}")
            lines.append(f"  -> Read `/skills/{name}/SKILL.md` for full instructions.")

        lines.append("")
        lines.append(
            "**Usage:** When a task matches a skill's description, call `read_skill_file` "
            "with `/skills/{name}/SKILL.md` before following the skill workflow."
        )
        lines.append(
            "**IMPORTANT:** `/skills/` is virtual storage backed by MongoDB, not a real "
            "filesystem path. Do not shell-access it; use `list_skills` and `read_skill_file`."
        )
        return "\n".join(lines)

    def public_view(self, user_id: str) -> dict[str, Any]:
        config = self.get(user_id)
        return {
            "llm_api_base": config.llm_api_base,
            "llm_api_key_set": bool(config.llm_api_key),
            "llm_model": config.llm_model,
            "active_llm_profile_id": config.active_llm_profile_id,
            "llm_profiles": [
                self._public_llm_profile(item, config.active_llm_profile_id)
                for item in config.llm_profiles
            ],
            "effective_llm_api_base": config.effective_llm_api_base(),
            "effective_llm_model": config.effective_llm_model(),
            "mcp_enabled": config.mcp_enabled,
            "mcp_config": config.mcp_config,
            "mcp_servers": config.mcp_servers,
            "skills_enabled": config.skills_enabled,
            "enabled_skills": config.enabled_skills,
            "skills": [
                {
                    **{
                        key: value
                        for key, value in skill.items()
                        if key not in {"content", "files"}
                    },
                    "file_count": len(skill.get("files") or {}) or (1 if skill.get("content") else 0),
                    "file_paths": sorted((skill.get("files") or {}).keys()),
                }
                for skill in config.skills
            ],
            "updated_at": config.updated_at,
        }

    def _public_llm_profile(self, profile: dict[str, Any], active_id: str = "") -> dict[str, Any]:
        return {
            "id": profile.get("id"),
            "name": profile.get("name"),
            "api_base": profile.get("api_base"),
            "api_key_set": bool(profile.get("api_key")),
            "model": profile.get("model"),
            "supports_vision": bool(profile.get("supports_vision", False)),
            "image_url_to_base64": bool(profile.get("image_url_to_base64", False)),
            "enabled": bool(profile.get("enabled", True)),
            "active": profile.get("id") == active_id,
            "created_at": profile.get("created_at"),
        }


_service = UserSettingsService()


def get_user_settings_service() -> UserSettingsService:
    return _service

from __future__ import annotations

import ast
import inspect
import json
import operator
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.infra.session.service import get_session_service
from src.infra.local_sandbox_runtime import (
    SandboxRuntimeError,
    get_sandbox_runtime,
)
from src.kernel.config import settings


class LocalToolError(Exception):
    pass


class LocalTool:
    def __init__(
        self,
        *,
        name: str,
        description: str,
        parameters: dict[str, Any],
        handler: Callable[[dict[str, Any], dict[str, Any]], str | Awaitable[str]],
    ) -> None:
        self.name = name
        self.description = description
        self.parameters = parameters
        self.handler = handler

    def openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    async def execute(self, args: dict[str, Any], context: dict[str, Any]) -> str:
        result = self.handler(args, context)
        if inspect.isawaitable(result):
            result = await result
        return str(result)


def _current_time(args: dict[str, Any], context: dict[str, Any]) -> str:
    del args, context
    return datetime.now(UTC).isoformat()


def _project_outline(args: dict[str, Any], context: dict[str, Any]) -> str:
    del args, context
    return "\n".join(
        [
            "LocalAgent layers:",
            "- API: FastAPI routes for auth, sessions, chat, status, cancel, resume.",
            "- Runtime: LocalTaskManager manages background runs, SSE streams, and cancellation.",
            "- Agent: Local agent catalog defines personas, system prompts, and tool access.",
            "- Tools: OpenAI-compatible tool calling executes local functions with trace events.",
            "- Storage: MongoDB persists users, sessions, runs, messages, settings, and run events.",
            "- Frontend: LocalAgent workspace with chat, sessions, runtime inspector, and event log.",
        ]
    )


def _list_sessions(args: dict[str, Any], context: dict[str, Any]) -> str:
    limit = int(args.get("limit") or 5)
    user_id = str(context.get("user_id") or "")
    sessions = get_session_service().list_sessions(user_id=user_id, limit=max(1, min(limit, 20)))
    if not sessions:
        return "No sessions found."
    return "\n".join(f"- {item.title} [{item.agent_id}] {item.id[:8]}" for item in sessions)


def _search_sessions(args: dict[str, Any], context: dict[str, Any]) -> str:
    query = str(args.get("query") or "").strip()
    limit = max(1, min(int(args.get("limit") or 5), 20))
    user_id = str(context.get("user_id") or "")
    if not query:
        raise LocalToolError("Missing query.")

    service = get_session_service()
    results = service.search_sessions(user_id=user_id, query=query, limit=limit)
    if not results:
        return f"No matching sessions for query: {query}"

    lines = [f"Session search results for: {query}"]
    for row in results:
        content = " ".join(str(row.get("content") or "").split())
        snippet = content[:220] + ("..." if len(content) > 220 else "")
        lines.append(
            f"- {row['title']} [{row['agent_id']}] session={row['session_id'][:8]} "
            f"role={row.get('role') or 'n/a'} updated={row['updated_at']} :: {snippet}"
        )
    return "\n".join(lines)


def _inspect_run_events(args: dict[str, Any], context: dict[str, Any]) -> str:
    run_id = str(args.get("run_id") or context.get("run_id") or "").strip()
    limit = max(1, min(int(args.get("limit") or 20), 80))
    user_id = str(context.get("user_id") or "")
    service = get_session_service()

    if not run_id:
        latest_run = service.get_latest_run_for_user(user_id)
        if latest_run is None:
            return "No runs found for current user."
        run_id = latest_run.id

    run = service.get_run(run_id)
    if run is None:
        return f"Run not found: {run_id}"
    session = service.get_session(run.session_id)
    if session is None or session.user_id != user_id:
        return "Run is not accessible for current user."

    events = service.list_run_events(run_id)[-limit:]
    summary = service.summarize_run_events(run_id)
    lines = [
        f"Run {run_id[:8]} status={run.status} agent={run.agent_id} events={summary['event_count']} tools={summary['tool_calls']}",
    ]
    for event in events:
        try:
            data = json.loads(event.data_json)
        except json.JSONDecodeError:
            data = {"raw": event.data_json}
        preview = json.dumps(data, ensure_ascii=False)[:260]
        lines.append(f"- {event.created_at} {event.event_type}: {preview}")
    return "\n".join(lines)


_SKIP_DIRS = {
    ".git",
    ".venv",
    ".venv_broken_20260719204832",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
    "data",
    "uploads",
}
_TEXT_SUFFIXES = {
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".html",
    ".css",
    ".md",
    ".txt",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".env",
    ".example",
}


def _safe_search_root(raw_path: str) -> Path:
    project_root = settings.project_root.resolve()
    requested = (project_root / raw_path).resolve() if raw_path else project_root
    if requested != project_root and project_root not in requested.parents:
        raise LocalToolError("Search path must stay inside the project root.")
    if not requested.exists():
        raise LocalToolError(f"Search path does not exist: {raw_path}")
    return requested


def _search_project_files(args: dict[str, Any], context: dict[str, Any]) -> str:
    del context
    query = str(args.get("query") or "").strip()
    raw_path = str(args.get("path") or "").strip().strip("/\\")
    limit = max(1, min(int(args.get("limit") or 20), 80))
    if not query:
        raise LocalToolError("Missing query.")

    root = _safe_search_root(raw_path)
    files = [root] if root.is_file() else root.rglob("*")
    matches: list[str] = []
    lowered_query = query.lower()
    project_root = settings.project_root.resolve()

    for file_path in files:
        if len(matches) >= limit:
            break
        if not file_path.is_file():
            continue
        if any(part in _SKIP_DIRS for part in file_path.parts):
            continue
        if file_path.suffix.lower() not in _TEXT_SUFFIXES and file_path.name != ".env.example":
            continue
        try:
            text = file_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for line_no, line in enumerate(text.splitlines(), start=1):
            if lowered_query in line.lower():
                rel = file_path.resolve().relative_to(project_root)
                snippet = line.strip()[:220]
                matches.append(f"- {rel}:{line_no}: {snippet}")
                break

    if not matches:
        return f"No project file matches for query: {query}"
    return "\n".join([f"Project file matches for: {query}", *matches])


async def _sandbox_status(args: dict[str, Any], context: dict[str, Any]) -> str:
    del args
    try:
        return await get_sandbox_runtime(context).status()
    except SandboxRuntimeError as exc:
        raise LocalToolError(str(exc)) from exc


async def _sandbox_list_files(args: dict[str, Any], context: dict[str, Any]) -> str:
    limit = max(1, min(int(args.get("limit") or 50), 200))
    try:
        return await get_sandbox_runtime(context).list_files(str(args.get("path") or "."), limit)
    except SandboxRuntimeError as exc:
        raise LocalToolError(str(exc)) from exc


async def _sandbox_read_file(args: dict[str, Any], context: dict[str, Any]) -> str:
    max_chars = max(1, min(int(args.get("max_chars") or 4000), 20000))
    try:
        return await get_sandbox_runtime(context).read_file(str(args.get("path") or ""), max_chars)
    except SandboxRuntimeError as exc:
        raise LocalToolError(str(exc)) from exc


async def _sandbox_write_file(args: dict[str, Any], context: dict[str, Any]) -> str:
    content = str(args.get("content") or "")
    try:
        return await get_sandbox_runtime(context).write_file(str(args.get("path") or ""), content)
    except SandboxRuntimeError as exc:
        raise LocalToolError(str(exc)) from exc


async def _sandbox_mkdir(args: dict[str, Any], context: dict[str, Any]) -> str:
    try:
        return await get_sandbox_runtime(context).mkdir(
            str(args.get("path") or ""),
            parents=bool(args.get("parents", True)),
        )
    except SandboxRuntimeError as exc:
        raise LocalToolError(str(exc)) from exc


async def _sandbox_execute(args: dict[str, Any], context: dict[str, Any]) -> str:
    raw_command = str(args.get("command") or "").strip()
    if not raw_command:
        raise LocalToolError("Missing command.")
    try:
        return await get_sandbox_runtime(context).execute(
            raw_command,
            str(args.get("cwd") or "."),
            int(args.get("timeout_seconds") or settings.LOCAL_SANDBOX_COMMAND_TIMEOUT_SECONDS),
        )
    except SandboxRuntimeError as exc:
        raise LocalToolError(str(exc)) from exc


async def _sandbox_search_files(args: dict[str, Any], context: dict[str, Any]) -> str:
    query = str(args.get("query") or "").strip()
    raw_path = str(args.get("path") or ".")
    limit = max(1, min(int(args.get("limit") or 50), 200))
    try:
        return await get_sandbox_runtime(context).search_files(query, raw_path, limit)
    except SandboxRuntimeError as exc:
        raise LocalToolError(str(exc)) from exc


async def _reveal_project(args: dict[str, Any], context: dict[str, Any]) -> str:
    from src.infra.local_artifacts import ArtifactError, get_local_artifact_service

    try:
        project_root = await get_sandbox_runtime(context).materialize_project(
            str(args.get("project_path") or ".")
        )
        artifact = get_local_artifact_service().create_project(
            user_id=str(context.get("user_id") or ""),
            session_id=str(context.get("session_id") or ""),
            run_id=str(context.get("run_id") or ""),
            sandbox_root=str(project_root.parent),
            project_path=project_root.name,
            name=str(args.get("name") or "") or None,
            description=str(args.get("description") or "") or None,
            template=str(args.get("template") or "") or None,
        )
    except (ArtifactError, SandboxRuntimeError) as exc:
        raise LocalToolError(str(exc)) from exc

    preview_url = f"/api/artifacts/{artifact['id']}/preview/"
    download_url = f"/api/artifacts/{artifact['id']}/download.zip"
    result = {
        "type": "project_reveal",
        "mode": "project" if artifact.get("entry") else "folder",
        "artifact_id": artifact["id"],
        "name": artifact["name"],
        "template": artifact["template"],
        "entry": artifact.get("entry"),
        "preview_url": preview_url,
        "download_url": download_url,
        "file_count": len(artifact.get("files") or []),
        "files": artifact.get("files", [])[:40],
        "message": "Project artifact registered. Use preview_url to preview it or download_url to download a ZIP.",
    }
    return json.dumps(result, ensure_ascii=False)


_SAFE_OPERATORS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_SAFE_UNARY: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _eval_expr(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_expr(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPERATORS:
        return _SAFE_OPERATORS[type(node.op)](_eval_expr(node.left), _eval_expr(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_UNARY:
        return _SAFE_UNARY[type(node.op)](_eval_expr(node.operand))
    raise LocalToolError("Only numeric arithmetic expressions are allowed.")


def _calculator(args: dict[str, Any], context: dict[str, Any]) -> str:
    del context
    expression = str(args.get("expression") or "").strip()
    if not expression:
        raise LocalToolError("Missing expression.")
    tree = ast.parse(expression, mode="eval")
    return str(_eval_expr(tree))


def _list_skills(args: dict[str, Any], context: dict[str, Any]) -> str:
    del args
    from src.infra.user_settings import get_user_settings_service

    user_id = str(context.get("user_id") or "")
    skills = get_user_settings_service().get(user_id).enabled_skill_items()
    if not skills:
        return "No enabled skills."
    lines = ["Available skills under /skills/:"]
    for skill in skills:
        name = str(skill.get("name") or "unnamed")
        description = str(skill.get("description") or "No description.")
        lines.append(f"- {name}: {description} -> /skills/{name}/SKILL.md")
    return "\n".join(lines)


def _read_skill_file(args: dict[str, Any], context: dict[str, Any]) -> str:
    from src.infra.user_settings import get_user_settings_service

    user_id = str(context.get("user_id") or "")
    path = str(args.get("path") or "").strip()
    if not path:
        raise LocalToolError("Missing skill file path.")
    try:
        return get_user_settings_service().read_skill_file(user_id, path)
    except ValueError as exc:
        raise LocalToolError(str(exc)) from exc


def _placeholder_persona_id(value: str) -> bool:
    normalized = str(value or "").strip().lower()
    return normalized in {
        "",
        "default",
        "general",
        "general-purpose",
        "general_purpose",
        "none",
        "null",
        "placeholder",
    }


async def _search_persona_presets(args: dict[str, Any], context: dict[str, Any]) -> str:
    from src.infra.persona_preset.manager import get_persona_preset_manager

    user_id = str(context.get("user_id") or "")
    query = str(args.get("query") or "").strip() or None
    tag = str(args.get("tag") or "").strip() or None
    limit = max(1, min(int(args.get("limit") or 20), 50))
    presets = await get_persona_preset_manager().list_presets(
        user_id=user_id,
        is_admin=False,
        q=query,
        tag=tag,
        limit=limit,
    )
    return json.dumps(
        {
            "success": True,
            "presets": [
                {
                    "id": preset.id,
                    "name": preset.name,
                    "description": preset.description,
                    "tags": preset.tags,
                    "avatar": preset.avatar,
                    "system_prompt_preview": preset.system_prompt[:300],
                }
                for preset in presets
            ],
        },
        ensure_ascii=False,
        default=str,
    )


async def _create_persona_preset(args: dict[str, Any], context: dict[str, Any]) -> str:
    from src.infra.persona_preset.manager import get_persona_preset_manager
    from src.kernel.schemas.persona_preset import (
        PersonaPresetCreate,
        PersonaPresetStatus,
        PersonaPresetVisibility,
    )

    user_id = str(context.get("user_id") or "")
    name = str(args.get("name") or "").strip()
    system_prompt = str(args.get("system_prompt") or "").strip()
    if not name:
        raise LocalToolError("Missing persona preset name.")
    if not system_prompt:
        raise LocalToolError("Missing persona preset system_prompt.")

    preset = await get_persona_preset_manager().create_preset(
        PersonaPresetCreate(
            name=name,
            description=str(args.get("description") or ""),
            avatar=args.get("avatar"),
            tags=list(args.get("tags") or []),
            system_prompt=system_prompt,
            starter_prompts=list(args.get("starter_prompts") or []),
            skill_names=list(args.get("skill_names") or []),
            visibility=PersonaPresetVisibility.PRIVATE,
            status=PersonaPresetStatus.PUBLISHED,
        ),
        user_id=user_id,
        is_admin=False,
    )
    return json.dumps(
        {
            "success": True,
            "action": "created",
            "preset": preset.model_dump(mode="json"),
            "message": f"Persona preset '{preset.name}' created.",
        },
        ensure_ascii=False,
        default=str,
    )


async def _ensure_persona_for_team_member(
    item: dict[str, Any],
    *,
    user_id: str,
    position: int,
) -> str:
    from src.infra.persona_preset.manager import get_persona_preset_manager
    from src.kernel.schemas.persona_preset import (
        PersonaPresetCreate,
        PersonaPresetStatus,
        PersonaPresetVisibility,
    )

    persona_preset_id = str(item.get("persona_preset_id") or "").strip()
    if not _placeholder_persona_id(persona_preset_id):
        return persona_preset_id

    role_name = str(item.get("role_name") or f"Team Member {position}").strip()
    role_instructions = str(item.get("role_instructions") or "").strip()
    system_prompt = str(item.get("system_prompt") or "").strip()
    if not system_prompt:
        system_prompt = (
            f"You are {role_name}, a specialist member in a reusable LocalAgent team. "
            "Follow the team's collaboration instructions, focus on your assigned role, "
            "use available tools when needed, and report concise, verifiable results. "
            f"Role-specific responsibility: {role_instructions or role_name}."
        )

    preset = await get_persona_preset_manager().create_preset(
        PersonaPresetCreate(
            name=role_name,
            description=str(item.get("description") or role_instructions or role_name)[:500],
            avatar=item.get("role_avatar") or item.get("avatar"),
            tags=list(item.get("role_tags") or item.get("tags") or ["team-role"]),
            system_prompt=system_prompt,
            starter_prompts=[],
            skill_names=list(item.get("skill_names") or []),
            visibility=PersonaPresetVisibility.PRIVATE,
            status=PersonaPresetStatus.PUBLISHED,
        ),
        user_id=user_id,
        is_admin=False,
    )
    return preset.id


async def _create_agent_team(args: dict[str, Any], context: dict[str, Any]) -> str:
    from src.infra.team.manager import get_team_manager
    from src.kernel.schemas.team import TeamCreate, TeamMemberCreate, TeamUpdate

    user_id = str(context.get("user_id") or "")
    name = str(args.get("name") or "").strip()
    raw_members = args.get("members") or []
    if not name:
        raise LocalToolError("Missing team name.")
    if not isinstance(raw_members, list) or not raw_members:
        raise LocalToolError("At least one team member is required.")

    members: list[TeamMemberCreate] = []
    for index, raw_item in enumerate(raw_members, start=1):
        if not isinstance(raw_item, dict):
            raise LocalToolError("Each team member must be an object.")
        persona_preset_id = await _ensure_persona_for_team_member(
            raw_item,
            user_id=user_id,
            position=index,
        )
        member_id = str(raw_item.get("member_id") or f"m-{index}").strip()
        members.append(
            TeamMemberCreate(
                member_id=member_id,
                persona_preset_id=persona_preset_id,
                agent_id=raw_item.get("agent_id"),
                model_id=raw_item.get("model_id"),
                role_name=str(raw_item.get("role_name") or f"Member {index}"),
                role_avatar=raw_item.get("role_avatar") or raw_item.get("avatar"),
                role_tags=list(raw_item.get("role_tags") or raw_item.get("tags") or []),
                role_instructions=str(raw_item.get("role_instructions") or ""),
                position=int(raw_item.get("position", index - 1)),
                enabled=bool(raw_item.get("enabled", True)),
            )
        )

    default_member_id = args.get("default_member_id") or members[0].member_id
    payload = {
        "name": name,
        "description": str(args.get("description") or ""),
        "avatar": args.get("avatar"),
        "tags": list(args.get("tags") or ["agent-team"]),
        "members": members,
        "default_member_id": default_member_id,
        "team_instructions": str(args.get("team_instructions") or ""),
        "starter_prompts": list(args.get("starter_prompts") or []),
    }
    manager = get_team_manager()
    team_id = str(args.get("team_id") or "").strip()
    if team_id:
        team = await manager.update_team(
            team_id,
            TeamUpdate(**payload),
            owner_user_id=user_id,
        )
        action = "updated"
    else:
        team = await manager.create_team(
            TeamCreate(**payload),
            owner_user_id=user_id,
        )
        action = "created"

    session_id = str(context.get("session_id") or "").strip()
    if session_id:
        try:
            get_session_service().merge_session_metadata(
                session_id,
                {
                    "team_id": team.id,
                    "team_name": team.name,
                },
            )
        except Exception:
            pass

    return json.dumps(
        {
            "success": True,
            "action": action,
            "team_id": team.id,
            "team": team.model_dump(mode="json"),
            "message": (
                f"Team '{team.name}' {action} and saved. "
                "Use this team_id in a Team Agent run to reuse it."
            ),
        },
        ensure_ascii=False,
        default=str,
    )


LOCAL_TOOLS: dict[str, LocalTool] = {
    "write_todos": LocalTool(
        name="write_todos",
        description=(
            "Create or update the visible task plan for this run. Use before multi-step "
            "or tool-heavy work, and update statuses as progress changes."
        ),
        parameters={
            "type": "object",
            "properties": {
                "todos": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {
                                "type": "string",
                                "description": "Short visible todo label.",
                            },
                            "activeForm": {
                                "type": "string",
                                "description": "Short active/progress form of the same todo.",
                            },
                            "status": {
                                "type": "string",
                                "enum": ["pending", "in_progress", "completed"],
                            },
                        },
                        "required": ["content", "status"],
                        "additionalProperties": True,
                    },
                }
            },
            "required": ["todos"],
            "additionalProperties": False,
        },
        handler=lambda args, context: "Todo list updated.",
    ),
    "current_time": LocalTool(
        name="current_time",
        description="Return current UTC time as ISO-8601.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=_current_time,
    ),
    "project_outline": LocalTool(
        name="project_outline",
        description="Explain LocalAgent's current engineering layers.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=_project_outline,
    ),
    "list_sessions": LocalTool(
        name="list_sessions",
        description="List recent sessions for the current user.",
        parameters={
            "type": "object",
            "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 20}},
            "additionalProperties": False,
        },
        handler=_list_sessions,
    ),
    "search_sessions": LocalTool(
        name="search_sessions",
        description="Search current user's saved session titles and messages by keyword.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=_search_sessions,
    ),
    "inspect_run_events": LocalTool(
        name="inspect_run_events",
        description="Inspect recent persisted SSE/runtime events for a run. Defaults to current run.",
        parameters={
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 80},
            },
            "additionalProperties": False,
        },
        handler=_inspect_run_events,
    ),
    "search_project_files": LocalTool(
        name="search_project_files",
        description="Search text files under the LocalAgent project root by keyword.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "path": {
                    "type": "string",
                    "description": "Optional project-relative path to limit the search, such as src or docs.",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 80},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=_search_project_files,
    ),
    "sandbox_status": LocalTool(
        name="sandbox_status",
        description="Show the active SearchAgent sandbox work_dir and isolation level.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=_sandbox_status,
    ),
    "sandbox_list_files": LocalTool(
        name="sandbox_list_files",
        description="List files under the active SearchAgent sandbox work_dir.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            "additionalProperties": False,
        },
        handler=_sandbox_list_files,
    ),
    "sandbox_read_file": LocalTool(
        name="sandbox_read_file",
        description="Read a UTF-8 text file from the active SearchAgent sandbox.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "max_chars": {"type": "integer", "minimum": 1, "maximum": 20000},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        handler=_sandbox_read_file,
    ),
    "sandbox_write_file": LocalTool(
        name="sandbox_write_file",
        description="Write a UTF-8 text file inside the active SearchAgent sandbox.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
        handler=_sandbox_write_file,
    ),
    "sandbox_mkdir": LocalTool(
        name="sandbox_mkdir",
        description="Create a directory inside the active SearchAgent sandbox work_dir.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Sandbox-relative directory path."},
                "parents": {
                    "type": "boolean",
                    "description": "Create parent directories if needed. Defaults to true.",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        handler=_sandbox_mkdir,
    ),
    "sandbox_execute": LocalTool(
        name="sandbox_execute",
        description=(
            "Execute a whitelisted command inside the active SearchAgent sandbox. "
            "The command runs without shell expansion, cwd is restricted to the sandbox, "
            "and output is truncated."
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Command line such as 'mkdir reports' or 'python script.py'.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Optional sandbox-relative working directory. Defaults to '.'.",
                },
                "timeout_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Optional timeout, capped by LOCAL_SANDBOX_COMMAND_TIMEOUT_SECONDS.",
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
        handler=_sandbox_execute,
    ),
    "sandbox_search_files": LocalTool(
        name="sandbox_search_files",
        description="Search text files inside the active local SearchAgent sandbox.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "path": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=_sandbox_search_files,
    ),
    "reveal_project": LocalTool(
        name="reveal_project",
        description=(
            "Register a generated sandbox project or folder as a previewable artifact. "
            "Call this after creating a multi-file webpage or frontend project."
        ),
        parameters={
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Sandbox-relative project directory, such as 'godfather'.",
                },
                "name": {"type": "string"},
                "description": {"type": "string"},
                "template": {
                    "type": "string",
                    "description": "Project type, such as static, vanilla, react, vue.",
                },
            },
            "required": ["project_path"],
            "additionalProperties": False,
        },
        handler=_reveal_project,
    ),
    "calculator": LocalTool(
        name="calculator",
        description="Evaluate a safe arithmetic expression.",
        parameters={
            "type": "object",
            "properties": {"expression": {"type": "string"}},
            "required": ["expression"],
            "additionalProperties": False,
        },
        handler=_calculator,
    ),
    "list_skills": LocalTool(
        name="list_skills",
        description="List enabled Skills from the virtual /skills/ namespace.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=_list_skills,
    ),
    "read_skill_file": LocalTool(
        name="read_skill_file",
        description="Read an enabled Skill file from virtual MongoDB-backed /skills/{name}/SKILL.md.",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Virtual path such as /skills/my-skill/SKILL.md.",
                }
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        handler=_read_skill_file,
    ),
    "search_persona_presets": LocalTool(
        name="search_persona_presets",
        description=(
            "Search reusable Persona Presets for team member roles. Use this before creating "
            "a team when existing roles may already fit the task."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Capability or role keyword."},
                "tag": {"type": "string", "description": "Optional exact tag filter."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "additionalProperties": False,
        },
        handler=_search_persona_presets,
    ),
    "create_persona_preset": LocalTool(
        name="create_persona_preset",
        description=(
            "Create a reusable Persona Preset for the current user. Use when no existing "
            "persona fits a team role."
        ),
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "description": {"type": "string"},
                "avatar": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "system_prompt": {"type": "string"},
                "starter_prompts": {"type": "array", "items": {"type": "object"}},
                "skill_names": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["name", "system_prompt"],
            "additionalProperties": False,
        },
        handler=_create_persona_preset,
    ),
    "create_agent_team": LocalTool(
        name="create_agent_team",
        description=(
            "Create or update a reusable Agent Team for the current user and persist it in MongoDB. "
            "Members can reference existing persona_preset_id values, or omit them so LocalAgent "
            "auto-creates private persona presets for those roles."
        ),
        parameters={
            "type": "object",
            "properties": {
                "team_id": {
                    "type": "string",
                    "description": "Existing team id to update. Omit to create a new team.",
                },
                "name": {"type": "string"},
                "description": {"type": "string"},
                "avatar": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "team_instructions": {
                    "type": "string",
                    "description": "Collaboration rules, routing order, review/synthesis policy.",
                },
                "default_member_id": {"type": "string"},
                "starter_prompts": {"type": "array", "items": {"type": "object"}},
                "members": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {
                            "member_id": {"type": "string"},
                            "persona_preset_id": {
                                "type": "string",
                                "description": "Existing persona id. Omit or pass null/default to auto-create.",
                            },
                            "agent_id": {
                                "type": "string",
                                "description": "Optional member agent mode, usually fast or search.",
                            },
                            "model_id": {"type": "string"},
                            "role_name": {"type": "string"},
                            "role_avatar": {"type": "string"},
                            "role_tags": {"type": "array", "items": {"type": "string"}},
                            "role_instructions": {"type": "string"},
                            "system_prompt": {
                                "type": "string",
                                "description": "Optional prompt used when auto-creating this role persona.",
                            },
                            "position": {"type": "integer", "minimum": 0},
                            "enabled": {"type": "boolean"},
                        },
                        "required": ["role_name"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["name", "members"],
            "additionalProperties": False,
        },
        handler=_create_agent_team,
    ),
}


def get_tool_schemas(tool_names: list[str]) -> list[dict[str, Any]]:
    return [LOCAL_TOOLS[name].openai_schema() for name in tool_names if name in LOCAL_TOOLS]


async def execute_local_tool(name: str, args: dict[str, Any], context: dict[str, Any]) -> str:
    tool = LOCAL_TOOLS.get(name)
    if tool is None:
        raise LocalToolError(f"Unknown tool: {name}")
    return await tool.execute(args, context)

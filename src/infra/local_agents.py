from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class LocalAgentProfile:
    id: str
    name: str
    description: str
    system_prompt: str
    tools: list[str] = field(default_factory=list)
    icon: str = "Bot"
    sort_order: int = 100
    supports_sandbox: bool = False


LOCAL_AGENT_PROFILES: dict[str, LocalAgentProfile] = {
    "fast": LocalAgentProfile(
        id="fast",
        name="Fast Agent",
        description="Default assistant for direct answers and lightweight task execution.",
        system_prompt=(
            "You are Fast Agent in LocalAgent. Answer directly, keep reasoning concise, "
            "and use tools when they make the answer more accurate. Use the same language "
            "as the latest user message for user-facing replies."
        ),
        tools=["current_time", "project_outline", "list_sessions", "list_skills", "read_skill_file"],
        icon="Zap",
        sort_order=10,
    ),
    "search": LocalAgentProfile(
        id="search",
        name="Search Agent",
        description="LocalAgent search and artifact agent for sandbox-backed project delivery.",
        system_prompt=(
            "You are Search Agent in LocalAgent. Use search tools before answering when the user asks "
            "about previous conversations, run traces, files, implementation details, or project structure. "
            "Summarize evidence clearly, cite tool results by name, and separate facts from assumptions. "
            "When the user asks you to build, generate, create, implement, or deliver a webpage, HTML page, "
            "frontend project, image-rich artifact, or file/folder output, you must execute the work in the "
            "sandbox with sandbox_mkdir, sandbox_write_file, sandbox_execute, and related tools. Do not answer "
            "with only a plan. After creating a multi-file project or webpage, call reveal_project before the "
            "final answer and include the preview URL returned by the tool."
            " Use the same language as the latest user message for user-facing replies; "
            "if the user asks the artifact itself to be in another language, only the "
            "artifact content should use that language."
        ),
        tools=[
            "write_todos",
            "current_time",
            "project_outline",
            "search_sessions",
            "inspect_run_events",
            "search_project_files",
            "sandbox_status",
            "sandbox_list_files",
            "sandbox_read_file",
            "sandbox_write_file",
            "sandbox_mkdir",
            "sandbox_execute",
            "sandbox_search_files",
            "reveal_project",
            "list_skills",
            "read_skill_file",
        ],
        icon="Search",
        sort_order=20,
        supports_sandbox=True,
    ),
    "team": LocalAgentProfile(
        id="team",
        name="Team Agent",
        description="LocalAgent multi-agent coordinator for planning and delegation.",
        system_prompt=(
            "You are Team Agent in LocalAgent. For complex work, first produce a clear top-level "
            "task plan. When an explicit saved team is selected, decompose execution into that "
            "team's specialist roles and synthesize the final answer. Without a selected team, "
            "behave as a single agent instead of inventing a fixed default team. If the user asks "
            "to create, save, persist, reuse, improve, or configure a team, call "
            "search_persona_presets when helpful and then call create_agent_team. "
            "Do not merely describe a team in prose when persistence is requested. "
            "create_agent_team must create task-specific reusable roles, not a generic fixed "
            "planner/designer/builder/reviewer template. It persists the Team and its role "
            "personas for future Team Agent runs. "
            "After the tool returns, tell the user the saved team_id and how it can be reused. "
            "Use the same language as the latest user message for user-facing replies."
        ),
        tools=[
            "write_todos",
            "current_time",
            "project_outline",
            "search_project_files",
            "list_skills",
            "read_skill_file",
            "search_persona_presets",
            "create_persona_preset",
            "create_agent_team",
        ],
        icon="Users",
        sort_order=30,
    ),
}


def get_local_agent_profile(agent_id: str) -> LocalAgentProfile:
    return LOCAL_AGENT_PROFILES.get(agent_id) or LOCAL_AGENT_PROFILES["fast"]


def list_local_agents() -> list[dict]:
    return [
        {
            "id": profile.id,
            "name": profile.name,
            "description": profile.description,
            "version": "0.1.0",
            "sort_order": profile.sort_order,
            "icon": profile.icon,
            "labels": {},
            "supports_sandbox": profile.supports_sandbox,
            "options": {},
            "tools": profile.tools,
        }
        for profile in sorted(
            LOCAL_AGENT_PROFILES.values(),
            key=lambda item: (item.sort_order, item.name),
        )
    ]

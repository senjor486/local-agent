from __future__ import annotations

from src.infra.session.service import get_session_service
from src.infra.tool.base import BaseTool, ToolResult


class ListSessionsTool(BaseTool):
    name = "list_sessions"
    description = "会话工具：列出当前用户最近的聊天会话。"

    async def execute(self, context, args: dict[str, object]) -> ToolResult:
        service = get_session_service()
        sessions = service.list_sessions(user_id=context.user_id, limit=10)
        if not sessions:
            content = "No sessions were found for this user yet."
        else:
            lines = [f"- {item.title} [{item.agent_id}] ({item.id[:8]})" for item in sessions]
            content = "\n".join(lines)
        return ToolResult(name=self.name, content=content, metadata={"count": len(sessions)})


class ProjectOutlineTool(BaseTool):
    name = "project_outline"
    description = "项目概览：展示 LocalAgent 的基础架构与分层说明。"

    async def execute(self, context, args: dict[str, object]) -> ToolResult:
        content = "\n".join(
            [
                "【项目分层说明】",
                "- API 层：FastAPI 路由，负责 chat、sessions、health 和 auth。",
                "- Agent 层：BaseGraphAgent、FastAgent、SearchAgent、TeamAgent。",
                "- Runtime 层：LangGraph/DeepAgents 驱动的执行内核，负责计划、工具调用和流式输出。",
                "- Infra 层：checkpoint、writer、backend、tool、LLM、skill 等基础设施。",
                "- Frontend 层：本地前端页面，用于聊天交互和登录。",
            ]
        )
        return ToolResult(name=self.name, content=content)


def register_builtin_tools() -> None:
    from src.infra.tool.registry import get_tool_registry

    registry = get_tool_registry()
    registry.bulk_register([ListSessionsTool(), ProjectOutlineTool()])
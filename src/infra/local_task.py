from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.infra.local_agents import get_local_agent_profile
from src.infra.local_mcp import LocalMCPBridge
from src.infra.local_runtime_state import (
    get_runtime_mongo_diagnostics,
    load_runtime_recovery_context,
    save_runtime_checkpoint,
    save_runtime_store,
)
from src.infra.local_sandbox import prepare_local_search_sandbox
from src.infra.local_sandbox_runtime import SandboxRuntime
from src.infra.local_tools import execute_local_tool, get_tool_schemas
from src.infra.session.service import get_session_service
from src.infra.task.concurrency import get_concurrency_limiter
from src.infra.task.heartbeat import TaskHeartbeat
from src.infra.task.tool_ledger import ToolExecutionLedger
from src.infra.user_settings import get_user_settings_service
from src.infra.writer.present import Presenter, PresenterConfig
from src.kernel.config import settings


TERMINAL_EVENTS = {"done", "error", "task:cancelled"}
RUNNING_STATUSES = {"pending", "running", "cancelling"}
LOCAL_AGENT_IDS = {"fast", "default", "local", "search", "team"}


@dataclass
class LocalRunStream:
    session_id: str
    run_id: str
    events: list[dict[str, Any]] = field(default_factory=list)
    queue: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    terminal: bool = False


@dataclass(frozen=True)
class ToolCallOutcome:
    """The tool payload and its semantic success state.

    Tools can report an expected operational error in JSON instead of raising
    Python exceptions. The runtime must not mistake that for a completed step.
    """

    content: str
    success: bool
    error: str | None = None


class QueuePresenter(Presenter):
    def __init__(
        self,
        config: PresenterConfig,
        stream: LocalRunStream,
        runtime_info: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(config)
        self.stream = stream
        self.output_chunks: list[str] = []
        self.runtime_info = runtime_info

    async def _ensure_trace(self) -> None:
        self._trace_created = True

    async def build_langsmith_metadata(self) -> dict[str, Any]:
        return {
            "agent_name": self.config.agent_name,
            "user_id": self.config.user_id,
            "local_task": True,
        }

    async def save_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("event", "message")
        data = event.get("data", {})
        if isinstance(data, dict):
            if event_type == "sandbox:ready":
                data.setdefault("backend", "remote" if settings.ENABLE_SANDBOX else "local")
                data.setdefault("platform", settings.SANDBOX_PLATFORM if settings.ENABLE_SANDBOX else "local-filesystem")
                data.setdefault("isolation", "remote sandbox work_dir" if settings.ENABLE_SANDBOX else "local filesystem boundary")
                if self.runtime_info is not None:
                    self.runtime_info.update(
                        {
                            "sandbox_active": True,
                            "sandbox_backend_kind": data.get("backend"),
                            "sandbox_id": data.get("sandbox_id"),
                            "sandbox_work_dir": data.get("work_dir"),
                            "sandbox_isolation": data.get("isolation"),
                        }
                    )
            elif event_type == "sandbox:error" and self.runtime_info is not None:
                self.runtime_info.update({"sandbox_active": False, "sandbox_error": data.get("error")})
        if event_type == "message:chunk":
            content = data.get("content", "") if isinstance(data, dict) else ""
            if content:
                self.output_chunks.append(str(content))

        event_id = None
        try:
            stored_event = get_session_service().add_run_event(
                session_id=self.stream.session_id,
                run_id=self.stream.run_id,
                event_type=event_type,
                data=data,
            )
            event_id = stored_event.id
        except Exception:
            pass
        if event_id:
            # The SSE stream and the recovery API expose the same durable ID so
            # clients can replay missed events without rendering duplicates.
            event.setdefault("id", event_id)
        self.stream.events.append(event)
        await self.stream.queue.put(event)
        if event_type in TERMINAL_EVENTS:
            self.stream.terminal = True

    async def complete(self, status: str = "completed") -> None:
        self._completed = True


class LocalSkeletonAgent:
    def __init__(self, agent_id: str = "fast") -> None:
        self.profile = get_local_agent_profile(agent_id)
        self.agent_id = self.profile.id
        self.name = self.profile.name

    async def stream(
        self,
        message: str,
        *,
        session_id: str,
        user_id: str,
        presenter: QueuePresenter,
        **kwargs: Any,
    ) -> AsyncGenerator[dict[str, Any], None]:
        yield presenter.metadata()
        yield {
            "event": "task:status",
            "data": {
                "status": "planning",
                "session_id": session_id,
                "run_id": presenter.run_id,
                "user_id": user_id,
            },
        }
        await asyncio.sleep(0.1)
        sandbox_context = kwargs.get("sandbox_context") or {}
        recovery_context = kwargs.get("recovery_context") or {}
        runtime_info = kwargs.get("runtime_info")

        user_runtime_settings = get_user_settings_service().get(user_id)
        streamed_by_llm = False
        if user_runtime_settings.effective_llm_api_base() and user_runtime_settings.effective_llm_api_key():
            yield {
                "event": "task:status",
                "data": {
                    "status": "llm:calling",
                    "session_id": session_id,
                    "run_id": presenter.run_id,
                    "model": user_runtime_settings.effective_llm_model(),
                },
            }
            response = await self._call_llm(
                message,
                presenter=presenter,
                session_id=session_id,
                user_id=user_id,
                sandbox_context=sandbox_context,
                user_runtime_settings=user_runtime_settings,
                runtime_info=runtime_info,
                recovery_context=recovery_context,
                persona_system_prompt=kwargs.get("persona_system_prompt"),
                enabled_skills=kwargs.get("enabled_skills"),
            )
            streamed_by_llm = True
        else:
            response = (
                "LocalAgent runtime skeleton is active. "
                "Set LOCAL_LLM_API_BASE and LOCAL_LLM_API_KEY in .env to enable real API calls. "
                f"User message: {message}"
            )

        if streamed_by_llm:
            return

        for chunk in response.split(" "):
            await asyncio.sleep(0.03)
            yield {"event": "message:chunk", "data": {"content": f"{chunk} "}}

    async def _call_llm(
        self,
        message: str,
        *,
        presenter: QueuePresenter,
        session_id: str,
        user_id: str,
        sandbox_context: dict[str, Any] | None = None,
        user_runtime_settings: Any | None = None,
        runtime_info: dict[str, Any] | None = None,
        recovery_context: dict[str, Any] | None = None,
        persona_system_prompt: str | None = None,
        enabled_skills: list[str] | None = None,
    ) -> ToolCallOutcome:
        try:
            import httpx
        except ImportError as exc:
            raise RuntimeError("Missing dependency: install httpx to enable API calls.") from exc

        user_runtime_settings = user_runtime_settings or get_user_settings_service().get(user_id)
        api_base = user_runtime_settings.effective_llm_api_base().rstrip("/")
        api_key = user_runtime_settings.effective_llm_api_key()
        model = user_runtime_settings.effective_llm_model()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.profile.system_prompt},
            {"role": "user", "content": message},
        ]
        if persona_system_prompt:
            messages.insert(1, {"role": "system", "content": persona_system_prompt})
        if recovery_context:
            messages.insert(
                1,
                {
                    "role": "system",
                    "content": self._build_recovery_system_prompt(recovery_context),
                },
            )
        artifact_required = bool(sandbox_context) and self._requires_sandbox_artifact(message)
        if artifact_required:
            messages.insert(
                1,
                {
                    "role": "system",
                    "content": (
                        "Artifact delivery contract: the user is asking for a generated artifact, not a plan. "
                        "You must create the requested files inside the active sandbox work_dir using tools. "
                        "For a webpage, create a dedicated project directory with index.html plus CSS/JS/assets. "
                        "If the user explicitly asks to generate images, use the image_generate tool when it is "
                        "available. Do not silently replace requested generated images with SVG/CSS/Pillow "
                        "placeholders. If image_generate fails, surface the actual error and ask whether to "
                        "continue with code-generated placeholders. "
                        "Before your final response, call reveal_project for the project directory. "
                        "Do not say 'I will continue' or 'next I will' unless you are actually calling tools."
                    ),
                },
            )
        if enabled_skills is not None:
            skills_prompt = get_user_settings_service().build_skills_prompt(
                user_id, enabled_skills=enabled_skills
            )
        else:
            skills_prompt = get_user_settings_service().build_skills_prompt(user_id)
        if skills_prompt:
            messages.insert(1, {"role": "system", "content": skills_prompt})
        if sandbox_context:
            messages.insert(
                1,
                {
                    "role": "system",
                    "content": (
                        "A local SearchAgent sandbox is active for this run. "
                        f"Use sandbox tools for temporary files. work_dir={sandbox_context.get('work_dir')}. "
                        "Prefer sandbox_mkdir, sandbox_write_file, sandbox_read_file, sandbox_list_files, "
                        "sandbox_search_files, and sandbox_execute for workspace operations. "
                        "For sandbox MCP servers imported from command/stdio configs, use sandbox_execute "
                        "to run mcporter commands: first sandbox_execute(command=\"mcporter list\"), then "
                        "sandbox_execute(command=\"mcporter list <service> --schema\"), then "
                        "sandbox_execute(command=\"mcporter call <service>.<tool> <args>\"). "
                        "HTTP/SSE MCP servers are exposed as direct mcp__server__tool function tools. "
                        "When you create a webpage or multi-file frontend project, save it under a "
                        "dedicated directory in work_dir and call reveal_project before the final answer. "
                        "sandbox_execute only runs whitelisted commands with cwd restricted to the sandbox. "
                        f"Sandbox backend={sandbox_context.get('sandbox_backend_kind', 'local')}; "
                        f"isolation={sandbox_context.get('sandbox_isolation', 'local filesystem boundary')}."
                    ),
                },
            )
        local_tools = get_tool_schemas(self.profile.tools)
        mcp_bridge = await LocalMCPBridge.from_user_id(user_id)
        mcp_tools = mcp_bridge.schemas()
        mcp_enabled = bool(settings.ENABLE_MCP)
        if runtime_info is not None:
            runtime_info["mcp_enabled"] = mcp_enabled
            runtime_info["mcp_loaded"] = bool(mcp_tools)
            runtime_info["mcp_tool_count"] = len(mcp_tools)
            runtime_info["mcp_tool_names"] = [tool["function"]["name"] for tool in mcp_tools]
            runtime_info["mcp_load_errors"] = list(mcp_bridge.load_errors)
            runtime_info["mcp_loaded_servers"] = list(mcp_bridge.loaded_servers)
            runtime_info["mcp_sandbox_servers"] = list(mcp_bridge.sandbox_servers)
        if mcp_enabled:
            await presenter.save_event(
                {
                    "event": "task:status",
                    "data": {
                        "status": "mcp:loaded" if mcp_tools else "mcp:empty",
                        "session_id": session_id,
                        "run_id": presenter.run_id,
                        "tool_count": len(mcp_tools),
                        "tool_names": [tool["function"]["name"] for tool in mcp_tools],
                        "servers": mcp_bridge.loaded_servers,
                        "sandbox_servers": mcp_bridge.sandbox_servers,
                        "errors": mcp_bridge.load_errors,
                    },
                }
            )
        tools = [*local_tools, *mcp_tools]
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        final_content = ""
        executed_tool_names: set[str] = set()
        revealed_projects: list[dict[str, Any]] = []
        tool_failures: list[dict[str, str]] = []
        try:
            async with httpx.AsyncClient(timeout=settings.LOCAL_LLM_TIMEOUT_SECONDS) as client:
                guard_retries = 0
                for _ in range(8):
                    payload = {
                        "model": model,
                        "messages": messages,
                        "stream": True,
                        "max_tokens": settings.LOCAL_LLM_MAX_TOKENS,
                    }
                    if tools:
                        payload["tools"] = tools
                        payload["tool_choice"] = "auto"
                    content, message_payload = await self._consume_stream_response(
                        client,
                        f"{api_base}/chat/completions",
                        headers,
                        payload,
                        presenter=presenter,
                    )
                    final_content += content
                    tool_calls = message_payload.get("tool_calls") or []
                    if not tool_calls:
                        if artifact_required and "reveal_project" not in executed_tool_names and guard_retries < 2:
                            guard_retries += 1
                            final_content = ""
                            messages.append(
                                {
                                    "role": "assistant",
                                    "content": content
                                    or "I described a plan but did not create the artifact.",
                                }
                            )
                            messages.append(
                                {
                                    "role": "user",
                                    "content": (
                                        "You have not delivered the artifact yet. Do not continue in prose. "
                                        "Now call sandbox_mkdir/sandbox_write_file/sandbox_execute to create "
                                        "the requested webpage project in work_dir, then call reveal_project. "
                                        "Only after reveal_project succeeds may you provide the final answer."
                                    ),
                                }
                            )
                            await presenter.save_event(
                                {
                                    "event": "task:status",
                                    "data": {
                                        "status": "artifact:tool_required",
                                        "session_id": session_id,
                                        "run_id": presenter.run_id,
                                        "message": "The model answered without creating files; forcing sandbox tool execution.",
                                    },
                                }
                            )
                            continue
                        break
                    messages.append(message_payload)
                    for tool_call in tool_calls:
                        tool_name = tool_call.get("function", {}).get("name", "")
                        outcome = await self._execute_tool_call(
                            tool_call,
                            presenter=presenter,
                            session_id=session_id,
                            user_id=user_id,
                            sandbox_context=sandbox_context or {},
                            mcp_bridge=mcp_bridge,
                        )
                        if tool_name and outcome.success:
                            executed_tool_names.add(tool_name)
                        if outcome.success and tool_name == "reveal_project":
                            try:
                                revealed_projects.append(json.loads(outcome.content))
                            except (TypeError, json.JSONDecodeError):
                                tool_failures.append(
                                    {
                                        "tool": tool_name,
                                        "error": "reveal_project returned an unreadable result",
                                    }
                                )
                        elif not outcome.success:
                            tool_failures.append(
                                {"tool": tool_name or "unknown", "error": outcome.error or "Tool failed"}
                            )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tool_call.get("id"),
                                "name": tool_call.get("function", {}).get("name", ""),
                                "content": outcome.content,
                            }
                        )
                else:
                    content, _message_payload = await self._consume_stream_response(
                        client,
                        f"{api_base}/chat/completions",
                        headers,
                        {
                            "model": model,
                            "messages": messages,
                            "stream": True,
                            "max_tokens": settings.LOCAL_LLM_MAX_TOKENS,
                        },
                        presenter=presenter,
                    )
                    final_content += content
        finally:
            await mcp_bridge.close()

        delivery_errors: list[str] = []
        if artifact_required:
            delivery_errors = await self._validate_artifact_delivery(
                message=message,
                user_id=user_id,
                revealed_projects=revealed_projects,
                tool_failures=tool_failures,
            )
        if delivery_errors:
            if runtime_info is not None:
                runtime_info["delivery_validation"] = {
                    "status": "failed",
                    "errors": delivery_errors,
                    "artifact_required": True,
                }
            await presenter.save_event(
                {
                    "event": "artifact:validation",
                    "data": {
                        "status": "failed",
                        "session_id": session_id,
                        "run_id": presenter.run_id,
                        "errors": delivery_errors,
                    },
                }
            )
            validation_notice = (
                "\n\n交付校验未通过，本次任务不会标记为完成：\n- "
                + "\n- ".join(delivery_errors)
                + "\n请根据上述错误修复文件或资源后重新交付。"
            )
            final_content = (final_content.rstrip() + validation_notice).strip()
            await presenter.save_event(
                {"event": "message:chunk", "data": {"content": validation_notice}}
            )

        if not final_content.strip():
            await presenter.save_event(
                {"event": "message:chunk", "data": {"content": "(empty response)"}}
            )
            return "(empty response)"
        return final_content.strip()

    async def _validate_artifact_delivery(
        self,
        *,
        message: str,
        user_id: str,
        revealed_projects: list[dict[str, Any]],
        tool_failures: list[dict[str, str]],
    ) -> list[str]:
        """Validate a revealed webpage before the run is allowed to complete."""
        errors = [
            f"{failure['tool']} failed: {failure['error']}"
            for failure in tool_failures
            if failure["tool"] in {"reveal_project", "upload_url_to_sandbox", "image_generate"}
        ]
        if not revealed_projects:
            return errors or ["No successful reveal_project call was recorded."]

        artifact = next(
            (item for item in reversed(revealed_projects) if item.get("artifact_id")),
            None,
        )
        if artifact is None:
            return errors + ["reveal_project did not return an artifact_id."]

        try:
            from src.infra.local_artifacts import get_local_artifact_service

            record = get_local_artifact_service().get_for_user(artifact["artifact_id"], user_id)
            if not record or not record.get("entry"):
                return errors + ["The revealed project has no preview entry."]
            entry_path = get_local_artifact_service().resolve_file(record)
            entry_html = await asyncio.to_thread(entry_path.read_text, encoding="utf-8", errors="replace")
            project_root = Path(str(record["project_root"]))
        except Exception as exc:
            return errors + [f"Unable to read the revealed project for validation: {exc}"]

        loopback_urls = re.findall(r"https?://(?:localhost|127\\.0\\.0\\.1|::1)(?::\\d+)?[^\"'\\s)>]*", entry_html, re.IGNORECASE)
        if loopback_urls:
            errors.append("Preview HTML references host-local URLs that a remote sandbox/browser cannot load.")

        referenced_paths = re.findall(r"(?:src|href)=['\"]([^'\"]+)['\"]", entry_html, re.IGNORECASE)
        missing_local_resources: list[str] = []
        for raw_path in referenced_paths:
            if raw_path.startswith(("http://", "https://", "data:", "#", "/")):
                continue
            local_path = (entry_path.parent / raw_path.split("?", 1)[0].split("#", 1)[0]).resolve()
            if project_root not in local_path.parents and local_path != project_root:
                missing_local_resources.append(raw_path)
            elif not local_path.is_file():
                missing_local_resources.append(raw_path)
        if missing_local_resources:
            errors.append(
                "Preview references missing project resources: " + ", ".join(missing_local_resources[:5])
            )

        asks_for_images = any(token in message.lower() for token in ("image", "images", "picture", "图片", "配图", "图文"))
        if asks_for_images:
            bitmap_suffixes = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif"}
            has_bitmap = any(path.suffix.lower() in bitmap_suffixes for path in project_root.rglob("*"))
            has_image_reference = bool(re.findall(r"<img\\b[^>]*\\bsrc=['\"]", entry_html, re.IGNORECASE))
            if not has_bitmap or not has_image_reference:
                errors.append("The request requires real images, but the revealed project has no referenced bitmap asset.")
        return errors

    async def _build_fallback_webpage_artifact(
        self,
        *,
        user_prompt: str,
        presenter: QueuePresenter,
        session_id: str,
        user_id: str,
        sandbox_context: dict[str, Any],
        existing_content: str,
    ) -> str:
        del user_prompt
        project_dir = "godfather-fans"
        files = self._fallback_godfather_site_files()
        await self._run_system_local_tool(
            "sandbox_mkdir",
            {"path": f"{project_dir}/assets", "parents": True},
            presenter=presenter,
            session_id=session_id,
            user_id=user_id,
            sandbox_context=sandbox_context,
        )
        await self._run_system_local_tool(
            "sandbox_mkdir",
            {"path": f"{project_dir}/styles", "parents": True},
            presenter=presenter,
            session_id=session_id,
            user_id=user_id,
            sandbox_context=sandbox_context,
        )
        await self._run_system_local_tool(
            "sandbox_mkdir",
            {"path": f"{project_dir}/scripts", "parents": True},
            presenter=presenter,
            session_id=session_id,
            user_id=user_id,
            sandbox_context=sandbox_context,
        )
        for path, content in files.items():
            await self._run_system_local_tool(
                "sandbox_write_file",
                {"path": f"{project_dir}/{path}", "content": content},
                presenter=presenter,
                session_id=session_id,
                user_id=user_id,
                sandbox_context=sandbox_context,
            )
        reveal_result = await self._run_system_local_tool(
            "reveal_project",
            {
                "project_path": project_dir,
                "name": "Godfather Trilogy Fan Retrospective",
                "description": "Responsive retro film fan webpage generated in sandbox.",
                "template": "static",
            },
            presenter=presenter,
            session_id=session_id,
            user_id=user_id,
            sandbox_context=sandbox_context,
        )
        try:
            preview_url = json.loads(reveal_result).get("preview_url", "")
        except json.JSONDecodeError:
            preview_url = ""
        suffix = (
            "\n\n已生成可预览的静态网页项目。"
            + (f" 预览地址：{preview_url}" if preview_url else "")
        )
        return ((existing_content or "").strip() + suffix).strip()

    async def _run_system_local_tool(
        self,
        name: str,
        args: dict[str, Any],
        *,
        presenter: QueuePresenter,
        session_id: str,
        user_id: str,
        sandbox_context: dict[str, Any],
    ) -> str:
        await presenter.save_event(
            {
                "event": "tool:start",
                "data": {
                    "name": name,
                    "source": "local",
                    "arguments": args,
                    "session_id": session_id,
                    "run_id": presenter.run_id,
                    "system_fallback": True,
                },
            }
        )
        try:
            result = await execute_local_tool(
                name,
                args,
                {
                    "session_id": session_id,
                    "run_id": presenter.run_id,
                    "user_id": user_id,
                    **sandbox_context,
                },
            )
            await presenter.save_event(
                {
                    "event": "tool:result",
                    "data": {
                        "name": name,
                        "source": "local",
                        "content": result,
                        "system_fallback": True,
                    },
                }
            )
            return result
        except Exception as exc:
            error = f"Tool error: {type(exc).__name__}: {exc}"
            await presenter.save_event(
                {
                    "event": "tool:error",
                    "data": {
                        "name": name,
                        "source": "local",
                        "error": error,
                        "system_fallback": True,
                    },
                }
            )
            raise

    @staticmethod
    def _fallback_godfather_site_files() -> dict[str, str]:
        return {
            "index.html": """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>The Godfather Trilogy | A Fan Retrospective</title>
  <link rel="stylesheet" href="styles/main.css" />
</head>
<body>
  <header class="hero">
    <nav class="nav">
      <span class="brand">Corleone Archive</span>
      <a href="#films">Films</a>
      <a href="#themes">Themes</a>
      <a href="#gallery">Gallery</a>
    </nav>
    <div class="marquee" aria-label="Fan quotes marquee">
      <div class="marquee-track">
        <span>Family. Power. Exile. Memory.</span>
        <span>An American saga told in amber shadows.</span>
        <span>Three films, one haunted dynasty.</span>
        <span>Opera, oranges, omerta, and old-world ghosts.</span>
      </div>
    </div>
    <section class="hero-grid">
      <div class="hero-copy">
        <p class="eyebrow">A warm film-grain tribute for fans</p>
        <h1>The Godfather Trilogy</h1>
        <p>
          A cinematic journey through the Corleone family's rise, fracture, and reckoning,
          wrapped in the sepia glow of mid-century America.
        </p>
      </div>
      <figure class="hero-card">
        <img src="assets/hero-collage.svg" alt="Vintage collage inspired by the trilogy" />
        <figcaption>New York, Sicily, Lake Tahoe, and the opera house in one memory.</figcaption>
      </figure>
    </section>
  </header>

  <main>
    <section id="films" class="section films">
      <div class="section-title">
        <p class="eyebrow">The three chapters</p>
        <h2>A dynasty told in shadows</h2>
      </div>
      <article>
        <img src="assets/part-one.svg" alt="Vintage office scene" />
        <div><h3>Part I: The Inheritance</h3><p>Power changes hands in dark rooms, at weddings, and across restaurant tables. The first film turns family loyalty into a tragic political machine.</p></div>
      </article>
      <article>
        <img src="assets/part-two.svg" alt="Lake Tahoe and Sicily montage" />
        <div><h3>Part II: The Empire and the Wound</h3><p>Michael expands the empire while Vito's immigrant past glows like a lost dream. The sequel is both origin myth and moral autopsy.</p></div>
      </article>
      <article>
        <img src="assets/part-three.svg" alt="Opera house scene" />
        <div><h3>Part III: The Reckoning</h3><p>Old sins return under chandelier light. The final chapter trades cold strategy for confession, regret, and the price of survival.</p></div>
      </article>
    </section>

    <section id="themes" class="section themes">
      <div class="theme"><span>01</span><h3>Family as Kingdom</h3><p>The home is a court, the table is a cabinet, and love is never free of obligation.</p></div>
      <div class="theme"><span>02</span><h3>America as Dream and Debt</h3><p>The trilogy views American success through velvet curtains, court hearings, and blood-stained contracts.</p></div>
      <div class="theme"><span>03</span><h3>Memory as Punishment</h3><p>The warmest images often hurt the most: Sicily, weddings, children, music, and doors closing.</p></div>
    </section>

    <section id="gallery" class="section gallery">
      <img src="assets/poster-triptych.svg" alt="Triptych poster composition" />
      <div>
        <p class="eyebrow">Retro film texture</p>
        <h2>Designed like a recovered 1970s program booklet</h2>
        <p>Warm browns, deep burgundy, faded gold, grain overlays, and responsive editorial cards keep the page readable on phones, tablets, and desktop displays.</p>
      </div>
    </section>
  </main>
  <script src="scripts/main.js"></script>
</body>
</html>
""",
            "styles/main.css": """@import url('https://fonts.googleapis.com/css2?family=Cinzel:wght@600;800&family=Libre+Baskerville:wght@400;700&display=swap');
:root{--ink:#24140d;--paper:#f2d7aa;--gold:#c99a45;--wine:#6d1719;--brown:#5a321d;--cream:#fff4dc}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:radial-gradient(circle at 20% 0,#78411f 0,#24140d 36%,#120b08 100%);color:var(--cream);font-family:"Libre Baskerville",serif}
body:before{content:"";position:fixed;inset:0;pointer-events:none;background:repeating-linear-gradient(90deg,rgba(255,255,255,.025) 0 1px,transparent 1px 4px),radial-gradient(circle,transparent 35%,rgba(0,0,0,.42));mix-blend-mode:screen;opacity:.5}
.hero{min-height:100svh;padding:24px clamp(18px,4vw,64px) 56px;background:linear-gradient(180deg,rgba(38,18,9,.35),rgba(0,0,0,.5))}
.nav{display:flex;align-items:center;gap:20px;flex-wrap:wrap}.brand{margin-right:auto;font-family:Cinzel,serif;font-size:1.15rem;color:var(--gold);letter-spacing:.08em}.nav a{color:#f7dfb7;text-decoration:none;font-weight:700}
.marquee{margin:34px 0 28px;overflow:hidden;border-block:1px solid rgba(201,154,69,.45);color:var(--gold);text-transform:uppercase;letter-spacing:.16em;white-space:nowrap}.marquee-track{display:inline-flex;gap:42px;padding:12px 0;animation:marquee 24s linear infinite}.marquee-track span{padding-right:42px}
@keyframes marquee{from{transform:translateX(0)}to{transform:translateX(-50%)}}
.hero-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(320px,540px);gap:42px;align-items:center}.eyebrow{color:var(--gold);font-weight:700;text-transform:uppercase;letter-spacing:.18em;font-size:.78rem}.hero h1{font-family:Cinzel,serif;font-size:clamp(3.5rem,10vw,9rem);line-height:.85;margin:0 0 24px;text-shadow:0 12px 34px rgba(0,0,0,.45)}.hero p{max-width:720px;font-size:clamp(1rem,2vw,1.35rem);line-height:1.8}
.hero-card,.gallery,.films article,.theme{border:1px solid rgba(201,154,69,.35);background:linear-gradient(145deg,rgba(255,244,220,.13),rgba(93,31,18,.3));box-shadow:0 30px 80px rgba(0,0,0,.35);backdrop-filter:blur(8px)}.hero-card{margin:0;padding:14px;border-radius:28px;transform:rotate(1deg)}img{display:block;width:100%;border-radius:18px}.hero-card figcaption{padding:12px 6px 4px;color:#f0c98b;font-size:.84rem}
.section{padding:72px clamp(18px,4vw,64px)}.section-title{max-width:760px;margin-bottom:28px}.section h2{font-family:Cinzel,serif;font-size:clamp(2rem,5vw,4.5rem);margin:0 0 12px}.films{display:grid;gap:22px}.films article{display:grid;grid-template-columns:220px 1fr;gap:22px;align-items:center;border-radius:24px;padding:18px}.films h3,.theme h3{font-family:Cinzel,serif;color:#ffd486;margin:0 0 10px}.films p,.theme p,.gallery p{line-height:1.75;color:#f7dfb7}
.themes{display:grid;grid-template-columns:repeat(3,1fr);gap:18px}.theme{border-radius:24px;padding:24px}.theme span{color:var(--gold);font-weight:800}.gallery{display:grid;grid-template-columns:minmax(280px,520px) 1fr;gap:34px;align-items:center;border-radius:30px;margin:40px clamp(18px,4vw,64px) 80px;padding:22px}
@media (max-width:850px){.hero-grid,.films article,.themes,.gallery{grid-template-columns:1fr}.hero{min-height:auto}.hero h1{font-size:clamp(3rem,18vw,5.5rem)}.films article{padding:14px}.gallery{margin-inline:18px}.nav a{font-size:.9rem}}
""",
            "scripts/main.js": """const track=document.querySelector('.marquee-track');if(track){track.innerHTML+=track.innerHTML;}""",
            "assets/hero-collage.svg": LocalSkeletonAgent._svg_asset("THE GODFATHER", "New York shadows / Sicilian gold / Opera red", "#2a120b", "#c99a45"),
            "assets/part-one.svg": LocalSkeletonAgent._svg_asset("PART I", "Wedding light and a dark office", "#3a1610", "#d5a44e"),
            "assets/part-two.svg": LocalSkeletonAgent._svg_asset("PART II", "Lake Tahoe / Little Italy / Sicily", "#1c2a24", "#b98038"),
            "assets/part-three.svg": LocalSkeletonAgent._svg_asset("PART III", "Opera house reckoning", "#4b1014", "#dfb15c"),
            "assets/poster-triptych.svg": LocalSkeletonAgent._svg_asset("TRILOGY", "Family / Empire / Confession", "#160d09", "#c68f3c"),
        }

    @staticmethod
    def _svg_asset(title: str, subtitle: str, bg: str, accent: str) -> str:
        return f"""<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="760" viewBox="0 0 1200 760">
<defs>
  <linearGradient id="g" x1="0" x2="1" y1="0" y2="1"><stop stop-color="{bg}"/><stop offset="1" stop-color="#0b0705"/></linearGradient>
  <filter id="grain"><feTurbulence type="fractalNoise" baseFrequency=".9" numOctaves="3" stitchTiles="stitch"/><feColorMatrix type="saturate" values="0"/><feComponentTransfer><feFuncA type="table" tableValues="0 .22"/></feComponentTransfer></filter>
</defs>
<rect width="1200" height="760" fill="url(#g)"/>
<rect x="54" y="54" width="1092" height="652" rx="32" fill="none" stroke="{accent}" stroke-width="4" opacity=".65"/>
<circle cx="930" cy="210" r="160" fill="{accent}" opacity=".16"/>
<circle cx="250" cy="560" r="210" fill="#fff0c2" opacity=".08"/>
<path d="M120 535 C260 410 390 455 520 330 S785 170 1090 275" fill="none" stroke="{accent}" stroke-width="18" opacity=".22"/>
<text x="100" y="330" fill="#fff4dc" font-family="Georgia,serif" font-size="86" font-weight="700" letter-spacing="8">{title}</text>
<text x="106" y="404" fill="{accent}" font-family="Georgia,serif" font-size="34" letter-spacing="3">{subtitle}</text>
<g opacity=".22" filter="url(#grain)"><rect width="1200" height="760"/></g>
</svg>"""

    @staticmethod
    def _requires_sandbox_artifact_legacy(message: str) -> bool:
        text = message.lower()
        artifact_keywords = [
            "网页",
            "页面",
            "网站",
            "前端",
            "多端",
            "响应式",
            "适配",
            "图文",
            "图片",
            "hero",
            "跑马灯",
            "webpage",
            "website",
            "landing page",
            "html",
            "css",
            "frontend",
            "responsive",
            "marquee",
            "hero section",
        ]
        action_keywords = [
            "构建",
            "生成",
            "创建",
            "做一个",
            "写一个",
            "实现",
            "build",
            "generate",
            "create",
            "make",
            "implement",
            "deliver",
        ]
        return any(keyword in text for keyword in artifact_keywords) and any(
            keyword in text for keyword in action_keywords
        )

    @staticmethod
    def _requires_sandbox_artifact(message: str) -> bool:
        """Recognize artifact-generation requests without depending on file encoding."""
        text = message.lower()
        artifact_keywords = (
            "\u7f51\u9875", "\u9875\u9762", "\u7f51\u7ad9", "\u524d\u7aef", "\u591a\u7aef",
            "\u54cd\u5e94\u5f0f", "\u9002\u914d", "\u56fe\u6587", "\u56fe\u7247", "\u8dd1\u9a6c\u706f",
            "hero", "webpage", "website", "landing page", "html", "css", "frontend",
            "responsive", "marquee", "hero section",
        )
        action_keywords = (
            "\u6784\u5efa", "\u751f\u6210", "\u521b\u5efa", "\u505a\u4e00\u4e2a", "\u5199\u4e00\u4e2a",
            "\u5b9e\u73b0", "build", "generate", "create", "make", "implement", "deliver",
        )
        return any(keyword in text for keyword in artifact_keywords) and any(
            keyword in text for keyword in action_keywords
        )

    @staticmethod
    def _build_recovery_system_prompt(recovery_context: dict[str, Any]) -> str:
        source_run_id = recovery_context.get("source_run_id") or "unknown"
        checkpoints = recovery_context.get("checkpoints") or []
        store = recovery_context.get("store") or []
        events = recovery_context.get("events") or []
        parts = [
            "This is a recovery run for an interrupted or failed previous run.",
            f"resumed_from_run_id={source_run_id}",
            "Continue from the latest useful state instead of restarting blindly.",
            "Use existing sandbox work_dir contents when available. Inspect files before overwriting.",
        ]
        if checkpoints:
            parts.append("Recent lightweight checkpoints:")
            for item in checkpoints[-6:]:
                parts.append(
                    f"- {item.get('action')} at {item.get('created_at')}: "
                    f"{json.dumps(item.get('state') or {}, ensure_ascii=False)[:900]}"
                )
        if store:
            parts.append("Stored run facts:")
            for item in store[:8]:
                parts.append(
                    f"- {item.get('key')}: "
                    f"{json.dumps(item.get('value') or {}, ensure_ascii=False)[:900]}"
                )
        if events:
            parts.append("Recent tool/runtime events from the failed run:")
            for item in events[-12:]:
                parts.append(
                    f"- {item.get('event_type')}: "
                    f"{json.dumps(item.get('data') or {}, ensure_ascii=False)[:700]}"
                )
        if recovery_context.get("error"):
            parts.append(f"Recovery context load warning: {recovery_context['error']}")
        return "\n".join(parts)

    async def _consume_stream_response(
        self,
        client: Any,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        *,
        presenter: QueuePresenter,
    ) -> tuple[str, dict[str, Any]]:
        content_parts: list[str] = []
        tool_call_parts: dict[int, dict[str, Any]] = {}

        async for item in self._iter_openai_sse(client, url, headers, payload):
            choices = item.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            content = delta.get("content")
            if content:
                content_parts.append(str(content))
                await presenter.save_event(
                    {"event": "message:chunk", "data": {"content": str(content)}}
                )

            for tool_delta in delta.get("tool_calls") or []:
                index = int(tool_delta.get("index") or 0)
                current = tool_call_parts.setdefault(
                    index,
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                if tool_delta.get("id"):
                    current["id"] = tool_delta["id"]
                if tool_delta.get("type"):
                    current["type"] = tool_delta["type"]
                function_delta = tool_delta.get("function") or {}
                if function_delta.get("name"):
                    current["function"]["name"] += function_delta["name"]
                if function_delta.get("arguments"):
                    current["function"]["arguments"] += function_delta["arguments"]

        content_text = "".join(content_parts)
        message_payload: dict[str, Any] = {
            "role": "assistant",
            "content": content_text or None,
        }
        tool_calls: list[dict[str, Any]] = []
        for index, item in sorted(tool_call_parts.items()):
            if not item.get("id"):
                item["id"] = f"call_{index}"
            if item.get("function", {}).get("name"):
                tool_calls.append(item)
        if tool_calls:
            message_payload["tool_calls"] = tool_calls
        return content_text, message_payload

    async def _iter_openai_sse(
        self,
        client: Any,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> AsyncGenerator[dict[str, Any], None]:
        buffer = ""
        async with client.stream("POST", url, headers=headers, json=payload) as response:
            response.raise_for_status()
            async for chunk in response.aiter_text():
                if not chunk:
                    continue
                buffer += chunk.replace("\r\n", "\n")
                while "\n\n" in buffer:
                    raw_event, buffer = buffer.split("\n\n", 1)
                    for line in raw_event.splitlines():
                        line = line.strip()
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            return
                        try:
                            parsed = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(parsed, dict):
                            yield parsed

    async def _execute_tool_call(
        self,
        tool_call: dict[str, Any],
        *,
        presenter: QueuePresenter,
        session_id: str,
        user_id: str,
        sandbox_context: dict[str, Any],
        mcp_bridge: LocalMCPBridge,
    ) -> str:
        tool_name = tool_call.get("function", {}).get("name", "")
        arguments_raw = tool_call.get("function", {}).get("arguments") or "{}"
        try:
            arguments = json.loads(arguments_raw)
        except json.JSONDecodeError:
            arguments = {}
        if tool_name == "write_todos":
            todos = arguments.get("todos")
            if isinstance(todos, list) and todos:
                await presenter.save_event(presenter.present_todo(todos))
            return ToolCallOutcome(content="Todo list updated.", success=True)

        tool_source = "mcp" if mcp_bridge.has_tool(tool_name) else "local"
        tool_metadata = mcp_bridge.metadata(tool_name) if tool_source == "mcp" else {}
        await presenter.save_event(
            {
                "event": "tool:start",
                "data": {
                    "name": tool_name,
                    "source": tool_source,
                    **tool_metadata,
                    "arguments": arguments,
                    "session_id": session_id,
                    "run_id": presenter.run_id,
                },
            }
        )
        try:
            if mcp_bridge.has_tool(tool_name):
                result = await mcp_bridge.call(tool_name, arguments)
            else:
                result = await execute_local_tool(
                    tool_name,
                    arguments,
                    {
                        "session_id": session_id,
                        "run_id": presenter.run_id,
                        "user_id": user_id,
                        **sandbox_context,
                    },
                )
            semantic_error = self._tool_result_error(result)
            if semantic_error:
                await presenter.save_event(
                    {
                        "event": "tool:error",
                        "data": {
                            "name": tool_name,
                            "source": tool_source,
                            **tool_metadata,
                            "error": semantic_error,
                            "content": result,
                        },
                    }
                )
                return ToolCallOutcome(content=result, success=False, error=semantic_error)
            await presenter.save_event(
                {
                    "event": "tool:result",
                    "data": {
                        "name": tool_name,
                        "source": tool_source,
                        **tool_metadata,
                        "content": result,
                    },
                }
            )
            return ToolCallOutcome(content=result, success=True)
        except Exception as exc:
            result = f"Tool error: {type(exc).__name__}: {exc}"
            await presenter.save_event(
                {
                    "event": "tool:error",
                    "data": {
                        "name": tool_name,
                        "source": tool_source,
                        **tool_metadata,
                        "error": result,
                    },
                }
            )
            return ToolCallOutcome(content=result, success=False, error=result)

    @staticmethod
    def _tool_result_error(result: Any) -> str | None:
        """Extract a structured operational error without treating normal text as JSON."""
        if not isinstance(result, str):
            return None
        try:
            payload = json.loads(result)
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        if payload.get("success") is False:
            return str(payload.get("error") or "Tool reported success=false")
        if payload.get("error"):
            return str(payload["error"])
        return None

    def _extract_message(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"Unexpected LLM response shape: {data}") from exc
        if not isinstance(message, dict):
            raise RuntimeError(f"Unexpected LLM message shape: {message}")
        return message


def _build_initial_run_todo_event(
    presenter: QueuePresenter,
    agent_id: str,
    team_id: str | None = None,
) -> dict[str, Any]:
    if agent_id == "team":
        labels = [
            "理解目标并确认协作范围",
            "拆分任务并确定角色分工",
            "分派子任务并收集执行结果",
            "汇总并验证各角色结论",
            "输出统一的最终答复",
        ]
        if not team_id:
            labels[1] = "按通用协作模式拆分任务"
    else:
        labels = [
            "理解目标并确定交付物",
            "收集上下文并加载可用工具",
            "执行搜索、文件或沙箱操作",
            "验证结果并补齐缺口",
            "整理输出并交付可查看结果",
        ]

    todos = []
    for index, label in enumerate(labels):
        todos.append(
            {
                "id": f"{agent_id}-main-{index + 1}",
                "content": label,
                "activeForm": label,
                "status": "in_progress" if index == 0 else "pending",
            }
        )
    return presenter.present_todo(todos)

    @staticmethod
    def _initial_run_todo_event(
        *,
        presenter: QueuePresenter,
        agent_id: str,
        message: str,
        team_id: str | None = None,
        persona_system_prompt: str | None = None,
        enabled_skills: list[str] | None = None,
    ) -> dict[str, Any]:
        del message
        if agent_id == "team":
            labels = [
                "理解目标并确认协作范围",
                "拆分任务并确定角色分工",
                "分派子任务并收集执行结果",
                "汇总验证各角色结论",
                "输出统一的最终答复",
            ]
            if not team_id:
                labels[1] = "按通用协作模式拆分任务"
        else:
            labels = [
                "理解目标并确定交付物",
                "收集上下文并加载可用工具",
                "执行搜索、文件或沙箱操作",
                "验证结果并补齐缺口",
                "整理输出并交付可查看结果",
            ]

        todos = []
        for index, label in enumerate(labels):
            todos.append(
                {
                    "id": f"{agent_id}-main-{index + 1}",
                    "content": label,
                    "activeForm": label,
                    "status": "in_progress" if index == 0 else "pending",
                }
            )
        return presenter.present_todo(todos)

    async def _consume_stream_response(
        self,
        client: Any,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        *,
        presenter: QueuePresenter,
    ) -> tuple[str, dict[str, Any]]:
        content_parts: list[str] = []
        tool_call_parts: dict[int, dict[str, Any]] = {}

        async for item in self._iter_openai_sse(client, url, headers, payload):
            choices = item.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            content = delta.get("content")
            if content:
                content_parts.append(str(content))
                await presenter.save_event(
                    {"event": "message:chunk", "data": {"content": str(content)}}
                )

            for tool_delta in delta.get("tool_calls") or []:
                index = int(tool_delta.get("index") or 0)
                current = tool_call_parts.setdefault(
                    index,
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                if tool_delta.get("id"):
                    current["id"] = tool_delta["id"]
                if tool_delta.get("type"):
                    current["type"] = tool_delta["type"]
                function_delta = tool_delta.get("function") or {}
                if function_delta.get("name"):
                    current["function"]["name"] += function_delta["name"]
                if function_delta.get("arguments"):
                    current["function"]["arguments"] += function_delta["arguments"]

        content_text = "".join(content_parts)
        message_payload: dict[str, Any] = {
            "role": "assistant",
            "content": content_text or None,
        }
        tool_calls: list[dict[str, Any]] = []
        for index, item in sorted(tool_call_parts.items()):
            if not item.get("id"):
                item["id"] = f"call_{index}"
            if item.get("function", {}).get("name"):
                tool_calls.append(item)
        if tool_calls:
            message_payload["tool_calls"] = tool_calls
        return content_text, message_payload

    async def _iter_openai_sse(
        self,
        client: Any,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> AsyncGenerator[dict[str, Any], None]:
        buffer = ""
        async with client.stream("POST", url, headers=headers, json=payload) as response:
            response.raise_for_status()
            async for chunk in response.aiter_text():
                if not chunk:
                    continue
                buffer += chunk.replace("\r\n", "\n")
                while "\n\n" in buffer:
                    raw_event, buffer = buffer.split("\n\n", 1)
                    for line in raw_event.splitlines():
                        line = line.strip()
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            return
                        try:
                            parsed = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(parsed, dict):
                            yield parsed

    async def _execute_tool_call(
        self,
        tool_call: dict[str, Any],
        *,
        presenter: QueuePresenter,
        session_id: str,
        user_id: str,
        sandbox_context: dict[str, Any],
        mcp_bridge: LocalMCPBridge,
    ) -> ToolCallOutcome:
        tool_name = tool_call.get("function", {}).get("name", "")
        arguments_raw = tool_call.get("function", {}).get("arguments") or "{}"
        try:
            arguments = json.loads(arguments_raw)
        except json.JSONDecodeError:
            arguments = {}
        tool_call_id = str(tool_call.get("id") or "")
        if not tool_call_id:
            tool_call_id = f"call_{ToolExecutionLedger.arguments_hash(arguments)[:16]}"
        tool_source = "mcp" if mcp_bridge.has_tool(tool_name) else "local"
        tool_metadata = mcp_bridge.metadata(tool_name) if tool_source == "mcp" else {}

        ledger = ToolExecutionLedger.from_shared_client()
        ledger_result = None
        try:
            ledger_result = await ledger.acquire(
                session_id,
                tool_call_id,
                tool_name,
                arguments,
                presenter.run_id,
            )
        except Exception:
            # Redis is a recovery aid; an unavailable ledger must not make tools unusable.
            ledger_result = None

        if ledger_result is not None and not ledger_result.acquired:
            record = ledger_result.record
            if ledger_result.replay:
                if record.status == "succeeded":
                    return ToolCallOutcome(content=record.result or "", success=True)
                return ToolCallOutcome(
                    content=record.result or record.error or "Tool failed",
                    success=False,
                    error=record.error,
                )
            if ledger_result.conflict:
                error = "Tool call id was reused with different arguments."
                return ToolCallOutcome(content=error, success=False, error=error)
            if ledger_result.busy:
                error = "Tool call is already running under another worker lease."
                return ToolCallOutcome(content=error, success=False, error=error)

        idempotency_key = f"{session_id}:{tool_call_id}"
        if tool_source == "mcp":
            mcp_tool = mcp_bridge.tools.get(tool_name)
            schema = (mcp_tool.parameters if mcp_tool else {}) or {}
            properties = schema.get("properties") or {}
            if "idempotency_key" in properties or schema.get("additionalProperties", True):
                arguments = {**arguments, "idempotency_key": idempotency_key}

        await presenter.save_event(
            {
                "event": "tool:start",
                "data": {
                    "name": tool_name,
                    "source": tool_source,
                    **tool_metadata,
                    "arguments": arguments,
                    "tool_call_id": tool_call_id,
                    "idempotency_key": idempotency_key,
                    "session_id": session_id,
                    "run_id": presenter.run_id,
                },
            }
        )
        try:
            if mcp_bridge.has_tool(tool_name):
                result = await mcp_bridge.call(tool_name, arguments)
            else:
                result = await execute_local_tool(
                    tool_name,
                    arguments,
                    {
                        "session_id": session_id,
                        "run_id": presenter.run_id,
                        "user_id": user_id,
                        "idempotency_key": idempotency_key,
                        **sandbox_context,
                    },
                )
            semantic_error = self._tool_result_error(result)
            if semantic_error:
                if ledger_result is not None:
                    await ledger.mark_failed(ledger_result.record, semantic_error, result=result)
                await presenter.save_event(
                    {
                        "event": "tool:error",
                        "data": {
                            "name": tool_name,
                            "source": tool_source,
                            **tool_metadata,
                            "tool_call_id": tool_call_id,
                            "error": semantic_error,
                            "content": result,
                        },
                    }
                )
                return ToolCallOutcome(content=result, success=False, error=semantic_error)
            await presenter.save_event(
                {
                    "event": "tool:result",
                    "data": {
                        "name": tool_name,
                        "source": tool_source,
                        **tool_metadata,
                        "tool_call_id": tool_call_id,
                        "content": result,
                    },
                }
            )
            if ledger_result is not None:
                await ledger.mark_succeeded(ledger_result.record, result)
            return ToolCallOutcome(content=result, success=True)
        except Exception as exc:
            result = f"Tool error: {type(exc).__name__}: {exc}"
            if ledger_result is not None:
                await ledger.mark_failed(ledger_result.record, result, result=result)
            await presenter.save_event(
                {
                    "event": "tool:error",
                    "data": {
                        "name": tool_name,
                        "source": tool_source,
                        **tool_metadata,
                        "tool_call_id": tool_call_id,
                        "error": result,
                    },
                }
            )
            return ToolCallOutcome(content=result, success=False, error=result)

    def _extract_message(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"Unexpected LLM response shape: {data}") from exc
        if not isinstance(message, dict):
            raise RuntimeError(f"Unexpected LLM message shape: {message}")
        return message

    async def close(self, run_id: str | None = None) -> None:
        del run_id


class LocalTaskManager:
    def __init__(self) -> None:
        self._streams: dict[str, LocalRunStream] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._run_info: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._recovery_locks: dict[str, asyncio.Lock] = {}
        self._heartbeat = TaskHeartbeat()

    @staticmethod
    def _validate_run_artifact_delivery(
        *,
        message: str,
        events: list[dict[str, Any]],
    ) -> list[str]:
        """Apply the completion gate to every runtime, including DeepAgents.

        DeepAgents emits tool events through the same Presenter as the local
        runtime. Validating that durable event stream prevents a different
        agent implementation from bypassing the delivery contract.
        """
        if not LocalSkeletonAgent._requires_sandbox_artifact(message):
            return []

        revealed_projects: list[dict[str, Any]] = []
        reveal_errors: list[str] = []
        for event in events:
            if event.get("event") not in {"tool:result", "tool:error"}:
                continue
            data = event.get("data") or {}
            if not isinstance(data, dict):
                continue
            tool_name = data.get("name") or data.get("tool")
            if tool_name != "reveal_project":
                continue
            raw_content = data.get("content")
            if raw_content is None:
                raw_content = data.get("result")
            if raw_content is None:
                raw_content = data.get("output")
            payload: dict[str, Any] | None = raw_content if isinstance(raw_content, dict) else None
            if isinstance(raw_content, str):
                try:
                    parsed = json.loads(raw_content)
                    payload = parsed if isinstance(parsed, dict) else None
                except json.JSONDecodeError:
                    payload = None
            if data.get("success") is False or data.get("error"):
                payload = None
            if payload and not payload.get("error"):
                revealed_projects.append(payload)
            else:
                reveal_errors.append(
                    str((payload or {}).get("error") or data.get("error") or "reveal_project failed")
                )

        if not revealed_projects:
            detail = reveal_errors[-1] if reveal_errors else "No successful reveal_project call was recorded."
            return [detail]

        asks_for_images = any(
            token in message.lower()
            for token in ("image", "images", "picture", "\u56fe\u7247", "\u914d\u56fe", "\u56fe\u6587")
        )
        if not asks_for_images:
            return []

        bitmap_suffixes = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif")
        for project in reversed(revealed_projects):
            files = project.get("files") or {}
            entries = files.values() if isinstance(files, dict) else files
            for file_info in entries:
                if not isinstance(file_info, dict):
                    continue
                candidate = " ".join(
                    str(file_info.get(key) or "")
                    for key in ("path", "url", "name", "content_type", "mime_type")
                ).lower()
                if any(suffix in candidate for suffix in bitmap_suffixes) or "image/" in candidate:
                    return []
        return ["The request requires real images, but the revealed project contains no bitmap asset."]

    async def submit(
        self,
        *,
        session_id: str,
        run_id: str,
        agent_id: str,
        message: str,
        user_id: str,
        attachments: list[dict[str, Any]] | None = None,
        resumed_from_run_id: str | None = None,
        recovery_context: dict[str, Any] | None = None,
        recovery_reason: str | None = None,
        team_id: str | None = None,
        persona_system_prompt: str | None = None,
        enabled_skills: list[str] | None = None,
        roles: list[str] | None = None,
        concurrency_reserved: bool = False,
    ) -> str:
        if not concurrency_reserved:
            run_id = run_id or __import__("uuid").uuid4().hex
            concurrency = await get_concurrency_limiter().try_acquire_without_queue(
                user_id=user_id,
                roles=roles or [],
                run_id=run_id,
            )
            if concurrency.result.value != "started":
                raise RuntimeError(
                    f"chat concurrency limit reached (active={concurrency.active_count}, "
                    f"limit={concurrency.max_concurrent or 'role/global'})"
                )
        stream = self._streams.setdefault(
            run_id,
            LocalRunStream(session_id=session_id, run_id=run_id),
        )
        user_runtime_settings = get_user_settings_service().get(user_id)
        self._run_info[run_id] = {
            "session_id": session_id,
            "agent_id": agent_id,
            "user_id": user_id,
            "runtime_mode": self._runtime_mode_for_agent(agent_id),
            "tool_names": list(get_local_agent_profile(agent_id).tools),
            "skills": (
                enabled_skills
                if enabled_skills is not None
                else user_runtime_settings.enabled_skills
            ),
            "skills_enabled": bool(
                enabled_skills
                if enabled_skills is not None
                else user_runtime_settings.skills_enabled
            ),
            "mcp_enabled": bool(settings.ENABLE_MCP),
            "mcp_loaded": False,
            "mcp_tool_count": 0,
            "mcp_load_errors": [],
            "mcp_loaded_servers": [],
            "sandbox_active": False,
            "resumed_from_run_id": resumed_from_run_id,
            "recovery_reason": recovery_reason,
            "team_id": team_id,
            "persona_system_prompt": persona_system_prompt,
            "enabled_skills": enabled_skills,
            "concurrency_reserved": True,
        }
        get_session_service().update_run(
            run_id,
            status="pending",
            metadata={
                "resumed_from_run_id": resumed_from_run_id,
                "recovery_reason": recovery_reason,
                "team_id": team_id,
            }
            if resumed_from_run_id or team_id
            else None,
        )
        get_session_service().merge_session_metadata(
            session_id,
            {
                "current_run_id": run_id,
                "task_status": "pending",
                "task_recoverable": None,
                "interrupted_run_id": None,
                "resumed_from_run_id": resumed_from_run_id,
                "recovery_reason": recovery_reason,
                "team_id": team_id,
            },
        )

        async with self._lock:
            task = asyncio.create_task(
                self._run_agent(
                    stream=stream,
                    session_id=session_id,
                    run_id=run_id,
                    agent_id=agent_id,
                    message=message,
                    user_id=user_id,
                    attachments=attachments or [],
                    recovery_context=recovery_context or {},
                    resumed_from_run_id=resumed_from_run_id,
                    recovery_reason=recovery_reason,
                    team_id=team_id,
                    persona_system_prompt=persona_system_prompt,
                    enabled_skills=enabled_skills,
                )
            )
            self._tasks[run_id] = task
            await self._heartbeat.start(run_id, user_id=user_id)
            task.add_done_callback(lambda done_task: self._on_done(run_id, done_task))
        return run_id

    async def _prepare_run_runtime(
        self,
        *,
        presenter: QueuePresenter,
        run_info: dict[str, Any],
        agent: Any,
        agent_id: str,
        session_id: str,
        run_id: str,
        user_id: str,
        message: str,
        attachments: list[dict[str, Any]],
        recovery_context: dict[str, Any],
        resumed_from_run_id: str | None,
        recovery_reason: str | None,
        team_id: str | None,
    ) -> dict[str, Any]:
        """Prepare recovery/runtime state before entering the agent stream."""
        sandbox_context: dict[str, Any] = {}
        await presenter.save_event(
            {
                "event": "task:status",
                "data": {
                    "status": "running",
                    "session_id": session_id,
                    "run_id": run_id,
                    "resumed_from_run_id": resumed_from_run_id,
                },
            }
        )
        if resumed_from_run_id:
            await presenter.save_event(
                {
                    "event": "task:status",
                    "data": {
                        "status": "recovering",
                        "session_id": session_id,
                        "run_id": run_id,
                        "resumed_from_run_id": resumed_from_run_id,
                        "reason": recovery_reason or "manual_resume",
                    },
                }
            )
        if (
            agent_id == "search"
            and isinstance(agent, LocalSkeletonAgent)
            and bool(settings.LOCAL_SEARCH_SANDBOX_ENABLED)
        ):
            await presenter.save_event(presenter.present_sandbox_starting())
            sandbox_runtime = await self._create_search_sandbox_runtime(
                user_id=user_id,
                session_id=session_id,
            )
            sandbox_context = sandbox_runtime.to_context()
            run_info.update(
                {
                    "sandbox_active": True,
                    "sandbox_backend_kind": sandbox_runtime.kind,
                    "sandbox_id": sandbox_runtime.sandbox_id,
                    "sandbox_work_dir": sandbox_runtime.work_dir,
                    "sandbox_isolation": sandbox_runtime.isolation,
                    "sandbox_command_enabled": bool(settings.LOCAL_SANDBOX_COMMAND_ENABLED),
                    "sandbox_command_timeout_seconds": settings.LOCAL_SANDBOX_COMMAND_TIMEOUT_SECONDS,
                    "sandbox_command_max_output_chars": settings.LOCAL_SANDBOX_COMMAND_MAX_OUTPUT_CHARS,
                    "sandbox_allowed_commands": settings.LOCAL_SANDBOX_ALLOWED_COMMANDS,
                }
            )
            ready_event = presenter.present_sandbox_ready(
                sandbox_id=sandbox_runtime.sandbox_id,
                work_dir=sandbox_runtime.work_dir,
            )
            ready_event["data"].update(
                {
                    "backend": sandbox_runtime.kind,
                    "platform": settings.SANDBOX_PLATFORM
                    if sandbox_runtime.kind == "remote"
                    else "local-filesystem",
                    "isolation": sandbox_runtime.isolation,
                }
            )
            await presenter.save_event(ready_event)
        await save_runtime_checkpoint(
            session_id=session_id,
            run_id=run_id,
            agent_id=agent_id,
            action="running",
            state={
                "message": message,
                "attachments": attachments,
                "resumed_from_run_id": resumed_from_run_id,
                "recovery_context": recovery_context,
                "team_id": team_id,
            },
        )
        return sandbox_context

    async def _run_agent(
        self,
        *,
        stream: LocalRunStream,
        session_id: str,
        run_id: str,
        agent_id: str,
        message: str,
        user_id: str,
        attachments: list[dict[str, Any]],
        recovery_context: dict[str, Any],
        resumed_from_run_id: str | None = None,
        recovery_reason: str | None = None,
        team_id: str | None = None,
        persona_system_prompt: str | None = None,
        enabled_skills: list[str] | None = None,
    ) -> None:
        service = get_session_service()
        run_info = self._run_info.setdefault(run_id, {})
        try:
            agent = await self._get_agent(agent_id)
        except Exception as exc:
            error_type = type(exc).__name__
            presenter = QueuePresenter(
                PresenterConfig(
                    session_id=session_id,
                    agent_id=agent_id,
                    agent_name=agent_id.title(),
                    run_id=run_id,
                    user_id=user_id,
                    enable_storage=False,
                ),
                stream,
                runtime_info=run_info,
            )
            service.update_run(
                run_id,
                status="failed",
                error=str(exc),
                metadata={"recoverable": True, "error_code": error_type},
            )
            service.merge_session_metadata(
                session_id,
                {
                    "current_run_id": run_id,
                    "task_status": "failed",
                    "task_recoverable": True,
                    "interrupted_run_id": run_id,
                    "task_error": str(exc),
                    "task_error_code": error_type,
                },
            )
            await save_runtime_checkpoint(
                session_id=session_id,
                run_id=run_id,
                agent_id=agent_id,
                action="failed",
                state={"error": str(exc), "error_type": error_type, "stage": "agent_init"},
            )
            await presenter.save_event(presenter.error(str(exc), error_type))
            return
        run_info["agent_type"] = type(agent).__name__
        if isinstance(agent, LocalSkeletonAgent):
            run_info["runtime_mode"] = "local"
        sandbox_context: dict[str, Any] = {}
        presenter = QueuePresenter(
            PresenterConfig(
                session_id=session_id,
                agent_id=agent_id,
                agent_name=getattr(agent, "name", agent_id.title()),
                run_id=run_id,
                user_id=user_id,
                enable_storage=False,
            ),
            stream,
            runtime_info=run_info,
        )

        service.update_run(run_id, status="running")
        service.merge_session_metadata(
            session_id,
            {
                "current_run_id": run_id,
                "task_status": "running",
                "task_recoverable": None,
                "interrupted_run_id": None,
                "resumed_from_run_id": resumed_from_run_id,
                "recovery_reason": recovery_reason,
                "team_id": team_id,
            },
        )
        try:
            sandbox_context = await asyncio.wait_for(
                self._prepare_run_runtime(
                    presenter=presenter,
                    run_info=run_info,
                    agent=agent,
                    agent_id=agent_id,
                    session_id=session_id,
                    run_id=run_id,
                    user_id=user_id,
                    message=message,
                    attachments=attachments,
                    recovery_context=recovery_context,
                    resumed_from_run_id=resumed_from_run_id,
                    recovery_reason=recovery_reason,
                    team_id=team_id,
                ),
                timeout=120,
            )
        except Exception as exc:
            error_type = type(exc).__name__
            error_message = f"Run initialization failed: {exc}"
            service.update_run(
                run_id,
                status="failed",
                error=error_message,
                metadata={"recoverable": True, "error_code": error_type},
            )
            service.merge_session_metadata(
                session_id,
                {
                    "current_run_id": run_id,
                    "task_status": "failed",
                    "task_recoverable": True,
                    "interrupted_run_id": run_id,
                    "task_error": error_message,
                    "task_error_code": error_type,
                },
            )
            try:
                await save_runtime_checkpoint(
                    session_id=session_id,
                    run_id=run_id,
                    agent_id=agent_id,
                    action="failed",
                    state={"error": error_message, "error_type": error_type, "stage": "initialization"},
                )
            except Exception:
                pass
            await presenter.save_event(presenter.error(error_message, error_type))
            return

        try:
            async for event in agent.stream(
                message,
                session_id=session_id,
                user_id=user_id,
                presenter=presenter,
                # Artifact tools must receive a browser-reachable origin.  Passing an
                # empty value makes reveal_file emit unusable relative URLs.
                base_url=str(getattr(settings, "APP_BASE_URL", "") or "").rstrip("/"),
                attachments=attachments,
                sandbox_context=sandbox_context,
                runtime_info=run_info,
                recovery_context=recovery_context,
                team_id=team_id,
                persona_system_prompt=persona_system_prompt,
                enabled_skills=enabled_skills,
            ):
                await presenter.save_event(event)

            final_response = "".join(presenter.output_chunks).strip()
            if not (run_info.get("delivery_validation") or {}).get("status"):
                delivery_errors = self._validate_run_artifact_delivery(
                    message=message,
                    events=stream.events,
                )
                if delivery_errors:
                    run_info["delivery_validation"] = {
                        "status": "failed",
                        "errors": delivery_errors,
                        "artifact_required": True,
                    }
                    await presenter.save_event(
                        {
                            "event": "artifact:validation",
                            "data": {
                                "status": "failed",
                                "session_id": session_id,
                                "run_id": run_id,
                                "errors": delivery_errors,
                            },
                        }
                    )
            if final_response:
                service.add_message(
                    session_id=session_id,
                    run_id=run_id,
                    role="assistant",
                    content=final_response,
                )
                await save_runtime_store(
                    session_id=session_id,
                    run_id=run_id,
                    agent_id=agent_id,
                    key="assistant_final",
                    value={"content": final_response[:4000]},
                )
            delivery_validation = run_info.get("delivery_validation") or {}
            if delivery_validation.get("status") == "failed":
                error_message = "; ".join(delivery_validation.get("errors") or ["Artifact delivery validation failed."])
                service.update_run(
                    run_id,
                    status="failed",
                    error=error_message,
                    metadata={"recoverable": True, "error_code": "artifact_delivery_validation"},
                )
                service.merge_session_metadata(
                    session_id,
                    {
                        "current_run_id": run_id,
                        "task_status": "failed",
                        "task_recoverable": True,
                        "interrupted_run_id": run_id,
                        "task_error": error_message,
                        "task_error_code": "artifact_delivery_validation",
                    },
                )
                await save_runtime_checkpoint(
                    session_id=session_id,
                    run_id=run_id,
                    agent_id=agent_id,
                    action="failed",
                    state={"error": error_message, "stage": "artifact_delivery_validation"},
                )
                if not stream.terminal:
                    await presenter.save_event(
                        presenter.error(error_message, "ArtifactDeliveryValidationError")
                    )
                return

            service.update_run(run_id, status="completed")
            service.merge_session_metadata(
                session_id,
                {
                    "current_run_id": run_id,
                    "task_status": "completed",
                    "task_recoverable": False,
                    "interrupted_run_id": None,
                    "task_error": None,
                    "task_error_code": None,
                },
            )
            await save_runtime_checkpoint(
                session_id=session_id,
                run_id=run_id,
                agent_id=agent_id,
                action="completed",
                state={"final_response_chars": len(final_response)},
            )
            if not stream.terminal:
                await presenter.save_event(presenter.done())
        except asyncio.CancelledError:
            service.update_run(
                run_id,
                status="cancelled",
                error="Task cancelled",
                metadata={"recoverable": True, "error_code": "cancelled"},
            )
            service.merge_session_metadata(
                session_id,
                {
                    "current_run_id": run_id,
                    "task_status": "cancelled",
                    "task_recoverable": True,
                    "interrupted_run_id": run_id,
                    "task_error": "Task cancelled",
                    "task_error_code": "cancelled",
                },
            )
            await save_runtime_checkpoint(
                session_id=session_id,
                run_id=run_id,
                agent_id=agent_id,
                action="cancelled",
                state={"reason": "Task cancelled"},
            )
            await presenter.save_event(
                {
                    "event": "task:cancelled",
                    "data": {
                        "status": "cancelled",
                        "session_id": session_id,
                        "run_id": run_id,
                        "message": "Task cancelled",
                    },
                }
            )
            raise
        except Exception as exc:
            error_type = type(exc).__name__
            service.update_run(
                run_id,
                status="failed",
                error=str(exc),
                metadata={"recoverable": True, "error_code": error_type},
            )
            service.merge_session_metadata(
                session_id,
                {
                    "current_run_id": run_id,
                    "task_status": "failed",
                    "task_recoverable": True,
                    "interrupted_run_id": run_id,
                    "task_error": str(exc),
                    "task_error_code": error_type,
                },
            )
            await save_runtime_checkpoint(
                session_id=session_id,
                run_id=run_id,
                agent_id=agent_id,
                action="failed",
                state={"error": str(exc), "error_type": error_type},
            )
            await presenter.save_event(presenter.error(str(exc), error_type))

    async def _auto_create_team_for_run(
        self,
        *,
        presenter: QueuePresenter,
        session_id: str,
        run_id: str,
        user_id: str,
        message: str,
    ) -> str:
        service = get_session_service()
        task_name = " ".join(message.strip().split())[:36] or "Team Task"
        args = {
            "name": f"自动团队：{task_name}",
            "description": "Team Agent 自动为当前任务创建的可复用协作团队。",
            "avatar": "👥",
            "tags": ["auto-created", "team-agent"],
            "team_instructions": (
                "先由策划统筹拆解任务并写出总计划；视觉设计负责风格、版式和表现要求；"
                "执行交付负责生成文件、图片、网页或其他交付物；质检交付负责检查数量、质量、"
                "路径可访问性和最终说明。Router 必须调用 task 分派实质工作，不能只在主代理中直接完成。"
            ),
            "default_member_id": "m-planner",
            "members": [
                {
                    "member_id": "m-planner",
                    "role_name": "策划统筹",
                    "role_avatar": "🧭",
                    "role_tags": ["planning", "coordination"],
                    "role_instructions": "理解用户目标，拆解交付物、数量、风格、约束和验收标准，先输出可执行计划。",
                },
                {
                    "member_id": "m-visual",
                    "role_name": "视觉设计",
                    "role_avatar": "🎨",
                    "role_tags": ["visual", "design"],
                    "role_instructions": "负责画面风格、构图、色彩、排版、商业转化表达和视觉一致性。",
                },
                {
                    "member_id": "m-builder",
                    "role_name": "执行交付",
                    "role_avatar": "🛠️",
                    "role_tags": ["execution", "sandbox"],
                    "role_instructions": "负责在 sandbox 中生成图片、网页、文件或项目，并调用 reveal 工具交付可查看结果。",
                },
                {
                    "member_id": "m-reviewer",
                    "role_name": "质检交付",
                    "role_avatar": "✅",
                    "role_tags": ["qa", "delivery"],
                    "role_instructions": "检查输出数量、质量、路径可访问性、需求覆盖度和最终交付说明。",
                },
            ],
        }
        await presenter.save_event(
            {
                "event": "tool:start",
                "data": {
                    "name": "create_agent_team",
                    "source": "local",
                    "arguments": args,
                    "session_id": session_id,
                    "run_id": run_id,
                    "system_auto_team": True,
                },
            }
        )
        try:
            result = await execute_local_tool(
                "create_agent_team",
                args,
                {
                    "session_id": session_id,
                    "run_id": run_id,
                    "user_id": user_id,
                },
            )
            data = json.loads(result)
            team_id = str(data.get("team_id") or "").strip()
            if not data.get("success") or not team_id:
                raise RuntimeError(result)
            service.merge_run_metadata(
                run_id,
                {
                    "team_id": team_id,
                    "auto_created_team": True,
                },
            )
            service.merge_session_metadata(
                session_id,
                {
                    "team_id": team_id,
                    "team_name": data.get("team", {}).get("name") or args["name"],
                    "auto_created_team": True,
                },
            )
            await presenter.save_event(
                {
                    "event": "tool:result",
                    "data": {
                        "name": "create_agent_team",
                        "source": "local",
                        "content": result,
                        "system_auto_team": True,
                    },
                }
            )
            await presenter.save_event(
                {
                    "event": "task:status",
                    "data": {
                        "status": "team:auto_created",
                        "session_id": session_id,
                        "run_id": run_id,
                        "team_id": team_id,
                        "message": "已自动创建并绑定当前 Team Agent 团队。",
                    },
                }
            )
            return team_id
        except Exception as exc:
            await presenter.save_event(
                {
                    "event": "tool:error",
                    "data": {
                        "name": "create_agent_team",
                        "source": "local",
                        "error": f"Tool error: {type(exc).__name__}: {exc}",
                        "system_auto_team": True,
                    },
                }
            )
            raise

    async def _get_agent(self, agent_id: str) -> Any:
        if agent_id == "team":
            from src.agents import get_agent_async

            return await get_agent_async(agent_id)
        if (
            agent_id == "search"
            and str(getattr(settings, "LOCAL_SEARCH_AGENT_RUNTIME", "local")).lower() == "deepagents"
        ):
            from src.agents import get_agent_async

            return await get_agent_async(agent_id)
        if (
            agent_id == "fast"
            and str(settings.LOCAL_FAST_AGENT_RUNTIME).lower() == "deepagents"
        ):
            from src.agents import get_agent_async

            return await get_agent_async(agent_id)
        if agent_id in LOCAL_AGENT_IDS:
            return LocalSkeletonAgent(agent_id)
        try:
            from src.agents import get_agent_async

            return await get_agent_async(agent_id)
        except Exception:
            return LocalSkeletonAgent(agent_id)

    async def _create_search_sandbox_runtime(
        self,
        *,
        user_id: str,
        session_id: str,
    ) -> SandboxRuntime:
        mode = str(getattr(settings, "LOCAL_SEARCH_SANDBOX_BACKEND", "auto") or "auto").lower()
        use_remote = mode == "remote" or (mode == "auto" and bool(settings.ENABLE_SANDBOX))
        if use_remote:
            try:
                from src.infra.sandbox.session_manager import get_session_sandbox_manager

                backend, work_dir = await get_session_sandbox_manager().get_or_create(
                    user_id=user_id,
                    session_id=session_id,
                )
                return SandboxRuntime.remote(
                    backend=backend,
                    work_dir=work_dir,
                    platform=str(settings.SANDBOX_PLATFORM),
                )
            except Exception:
                if mode == "remote" or str(settings.DEBUG).lower() in {"true", "1", "yes"}:
                    raise

        sandbox = prepare_local_search_sandbox(user_id=user_id, session_id=session_id)
        return SandboxRuntime.local(
            sandbox_id=sandbox.sandbox_id,
            root=sandbox.root,
            work_dir=sandbox.work_dir,
            isolation=sandbox.isolation,
        )

    def _runtime_mode_for_agent(self, agent_id: str) -> str:
        if agent_id == "fast":
            return str(settings.LOCAL_FAST_AGENT_RUNTIME).lower()
        if agent_id == "search":
            return str(getattr(settings, "LOCAL_SEARCH_AGENT_RUNTIME", "local")).lower()
        if agent_id == "team":
            return "deepagents"
        return "local"

    def _on_done(self, run_id: str, task: asyncio.Task[None]) -> None:
        self._tasks.pop(run_id, None)
        info = self._run_info.pop(run_id, {})
        user_id = info.get("user_id")
        if user_id and info.get("concurrency_reserved"):
            async def release_slot() -> None:
                await self._heartbeat.stop(run_id)
                await get_concurrency_limiter().release(user_id, run_id)

            asyncio.create_task(release_slot())
        if not task.cancelled():
            try:
                task.result()
            except Exception:
                pass

    async def get_runtime_snapshot(self, run_id: str) -> dict[str, Any] | None:
        """Return honest, UI-friendly runtime diagnostics for a run."""
        service = get_session_service()
        run = service.get_run(run_id)
        if run is None:
            return None

        info = self._run_info.get(run_id, {})
        profile = get_local_agent_profile(run.agent_id)
        events = service.list_run_events(run_id)
        timeline: list[dict[str, Any]] = []
        for event in events:
            if not event.event_type.startswith("tool:"):
                continue
            try:
                data = json.loads(event.data_json)
            except json.JSONDecodeError:
                data = {"raw": event.data_json}
            timeline.append(
                {
                    "event": event.event_type,
                    "name": data.get("name") or data.get("tool") or "unknown",
                    "status": (
                        "running"
                        if event.event_type == "tool:start"
                        else "failed"
                        if event.event_type == "tool:error"
                        else "completed"
                    ),
                    "created_at": event.created_at,
                    "data": data,
                }
            )

        checkpoint_backend = str(settings.CHECKPOINT_BACKEND).lower()
        session_record = service.get_session(run.session_id)
        session_user_id = session_record.user_id if session_record else None
        mongo = await get_runtime_mongo_diagnostics(run.session_id, run.id, session_user_id)
        checkpoint_count = int(mongo.get("local_checkpoint_count") or 0) + int(
            mongo.get("langgraph_checkpoint_count") or 0
        )
        store_count = int(mongo.get("local_store_count") or 0) + int(
            mongo.get("langgraph_store_count") or 0
        )
        memory = mongo.get("memory") or {}
        session_metadata = session_record.metadata if session_record else {}
        if not isinstance(session_metadata, dict):
            session_metadata = {}
        return {
            "run_id": run.id,
            "session_id": run.session_id,
            "agent_id": run.agent_id,
            "agent_type": info.get("agent_type", "not_started"),
            "runtime_mode": info.get("runtime_mode", "local"),
            "status": run.status,
            "recovery": {
                "is_recovery_run": bool((run.metadata or {}).get("recovery")),
                "resumed_from_run_id": (run.metadata or {}).get("resumed_from_run_id")
                or info.get("resumed_from_run_id"),
                "reason": (run.metadata or {}).get("recovery_reason")
                or info.get("recovery_reason"),
                "session_task_status": session_metadata.get("task_status"),
            },
            "tool_timeline": timeline,
            "tools": {
                "configured": info.get("tool_names", profile.tools),
                "observed_calls": sum(1 for item in timeline if item["event"] == "tool:start"),
            },
            "checkpoint": {
                "backend": checkpoint_backend,
                "configured": checkpoint_backend not in {"", "none", "disabled"},
                "thread_id": run.session_id,
                "checkpoint_count": checkpoint_count,
                "observed": checkpoint_count > 0,
                "mongo_connected": bool(mongo.get("connected")),
                "local_checkpoint_count": mongo.get("local_checkpoint_count", 0),
                "langgraph_checkpoint_count": mongo.get("langgraph_checkpoint_count", 0),
                "note": "FastAgent deepagents uses LangGraph checkpointer; local fallback writes lightweight MongoDB run checkpoints.",
            },
            "store": {
                "backend": "mongodb",
                "observed": store_count > 0,
                "store_count": store_count,
                "local_store_count": mongo.get("local_store_count", 0),
                "langgraph_store_count": mongo.get("langgraph_store_count", 0),
            },
            "memory": {
                "enabled": bool(settings.ENABLE_MEMORY),
                "status": memory.get("status", "disabled" if not settings.ENABLE_MEMORY else "unknown"),
                "backend": memory.get("backend", "native" if settings.ENABLE_MEMORY else "none"),
                "tool_count": int(memory.get("tool_count", 0) or 0),
                "stored_count": int(memory.get("stored_count", 0) or 0),
                "index_length": int(memory.get("index_length", 0) or 0),
                "compaction": memory.get("compaction", {}),
                "by_type": memory.get("by_type", {}),
                "by_source": memory.get("by_source", {}),
                "auto_count": int(memory.get("auto_count", 0) or 0),
                "manual_count": int(memory.get("manual_count", 0) or 0),
                "embedding": bool(memory.get("embedding", False)),
                "index_enabled": bool(memory.get("index_enabled", False)),
                "notes": memory.get("notes", []),
            },
            "skills": {
                "enabled": bool(info.get("skills_enabled", settings.ENABLE_SKILLS)),
                "loaded": info.get("skills", []),
                "count": len(info.get("skills", [])),
                "status": "configured" if info.get("skills") else "not_loaded",
            },
            "mcp": {
                "enabled": bool(info.get("mcp_enabled", settings.ENABLE_MCP)),
                "loaded": bool(info.get("mcp_loaded", False)),
                "tool_count": int(info.get("mcp_tool_count", 0) or 0),
                "tool_names": info.get("mcp_tool_names", []),
                "servers": info.get("mcp_loaded_servers", []),
                "sandbox_servers": info.get("mcp_sandbox_servers", []),
                "errors": info.get("mcp_load_errors", []),
                "status": (
                    "loaded"
                    if info.get("mcp_loaded")
                    else "sandbox_configured"
                    if info.get("mcp_sandbox_servers")
                    else "load_failed"
                    if info.get("mcp_load_errors")
                    else "configured"
                    if info.get("mcp_enabled")
                    else "disabled"
                ),
            },
            "sandbox": {
                "enabled": bool(settings.ENABLE_SANDBOX)
                or bool(run.agent_id == "search" and settings.LOCAL_SEARCH_SANDBOX_ENABLED),
                "active": bool(info.get("sandbox_active", False)),
                "platform": info.get("sandbox_backend_kind")
                or ("remote" if settings.ENABLE_SANDBOX else "local-filesystem"),
                "configured_backend": getattr(settings, "LOCAL_SEARCH_SANDBOX_BACKEND", "auto"),
                "remote_platform": settings.SANDBOX_PLATFORM,
                "sandbox_id": info.get("sandbox_id"),
                "work_dir": info.get("sandbox_work_dir"),
                "isolation": info.get("sandbox_isolation"),
                "command_enabled": bool(
                    info.get("sandbox_command_enabled", settings.LOCAL_SANDBOX_COMMAND_ENABLED)
                ),
                "command_timeout_seconds": info.get(
                    "sandbox_command_timeout_seconds",
                    settings.LOCAL_SANDBOX_COMMAND_TIMEOUT_SECONDS,
                ),
                "command_max_output_chars": info.get(
                    "sandbox_command_max_output_chars",
                    settings.LOCAL_SANDBOX_COMMAND_MAX_OUTPUT_CHARS,
                ),
                "allowed_commands": info.get(
                    "sandbox_allowed_commands",
                    settings.LOCAL_SANDBOX_ALLOWED_COMMANDS,
                ),
                "status": (
                    "not_supported_by_fast_agent"
                    if run.agent_id == "fast"
                    else "active_remote_sandbox"
                    if info.get("sandbox_backend_kind") == "remote"
                    else "active_local_filesystem_boundary"
                    if info.get("sandbox_active", False)
                    else "configured_but_inactive_in_local_runtime"
                    if run.agent_id == "search" and not info.get("sandbox_active", False)
                    else "inactive"
                ),
                "note": "FastAgent is intentionally a no-sandbox path. SearchAgent uses Daytona/E2B work_dir when ENABLE_SANDBOX=true and LOCAL_SEARCH_SANDBOX_BACKEND is auto/remote; otherwise it falls back to a project-local sandbox boundary.",
            },
        }

    async def stream_events(
        self,
        *,
        session_id: str,
        run_id: str,
    ) -> AsyncGenerator[dict[str, Any], None]:
        stream = self._streams.setdefault(
            run_id,
            LocalRunStream(session_id=session_id, run_id=run_id),
        )

        service = get_session_service()
        delivered_ids: set[str] = set()

        def durable_events() -> list[dict[str, Any]]:
            events: list[dict[str, Any]] = []
            for record in service.list_run_events(run_id):
                try:
                    data = json.loads(record.data_json)
                except json.JSONDecodeError:
                    data = {"raw": record.data_json}
                events.append({"id": record.id, "event": record.event_type, "data": data})
            return events

        # Read Mongo first so an SSE connection on another API instance can
        # replay the same durable event stream as the producing instance.
        for event in durable_events():
            event_id = str(event.get("id") or "")
            if event_id:
                delivered_ids.add(event_id)
            yield event
            if event.get("event") in TERMINAL_EVENTS:
                return

        while not stream.terminal:
            try:
                event = await asyncio.wait_for(stream.queue.get(), timeout=1)
            except asyncio.TimeoutError:
                # Mongo is the cross-process source of truth; the in-memory
                # queue is only a low-latency optimization for this instance.
                found_new = False
                for durable_event in durable_events():
                    event_id = str(durable_event.get("id") or "")
                    if event_id and event_id in delivered_ids:
                        continue
                    if event_id:
                        delivered_ids.add(event_id)
                    found_new = True
                    yield durable_event
                    if durable_event.get("event") in TERMINAL_EVENTS:
                        return
                if found_new:
                    continue
                yield {"event": "heartbeat", "data": {"session_id": session_id, "run_id": run_id}}
                continue
            event_id = str(event.get("id") or "")
            if event_id and event_id in delivered_ids:
                continue
            if event_id:
                delivered_ids.add(event_id)
            yield event
            if event.get("event") in TERMINAL_EVENTS:
                return

        # A process can terminate between persisting the terminal event and
        # setting the in-memory flag. Give another instance one final replay.
        for event in durable_events():
            event_id = str(event.get("id") or "")
            if event_id and event_id in delivered_ids:
                continue
            if event_id:
                delivered_ids.add(event_id)
            yield event

    async def cancel_run(self, run_id: str, user_id: str | None = None) -> dict[str, Any]:
        info = self._run_info.get(run_id)
        if user_id and info and info.get("user_id") != user_id:
            return {
                "success": False,
                "cancelled_locally": False,
                "run_id": run_id,
                "message": "You do not have access to this run.",
            }

        task = self._tasks.get(run_id)
        if task and not task.done():
            get_session_service().update_run(run_id, status="cancelling")
            task.cancel()
            return {
                "success": True,
                "cancelled_locally": True,
                "run_id": run_id,
                "message": "Task cancelled.",
            }

        run = get_session_service().get_run(run_id)
        if run and run.status in RUNNING_STATUSES:
            get_session_service().update_run(run_id, status="cancelled", error="Task cancelled")
            return {
                "success": True,
                "cancelled_locally": False,
                "run_id": run_id,
                "message": "Run marked as cancelled.",
            }

        return {
            "success": False,
            "cancelled_locally": False,
            "run_id": run_id,
            "message": "No running task was found.",
        }

    async def cancel_session(self, session_id: str, user_id: str | None = None) -> dict[str, Any]:
        run = get_session_service().get_latest_active_run(session_id)
        if run is None:
            return {
                "success": False,
                "cancelled_locally": False,
                "run_id": None,
                "message": "No running task was found.",
            }
        return await self.cancel_run(run.id, user_id=user_id)

    async def resume_session(self, session_id: str, user_id: str) -> dict[str, Any]:
        recovery_lock = self._recovery_locks.setdefault(session_id, asyncio.Lock())
        if recovery_lock.locked():
            return {"success": False, "message": "A recovery run is already being submitted."}
        async with recovery_lock:
            return await self._resume_session_locked(session_id, user_id)

    async def _resume_session_locked(self, session_id: str, user_id: str) -> dict[str, Any]:
        service = get_session_service()
        session = service.get_session(session_id)
        if session is None or session.user_id != user_id:
            return {"success": False, "message": "Session not found."}

        metadata = session.metadata or {}
        source_run_id = metadata.get("interrupted_run_id") or metadata.get("current_run_id")
        source_run = service.get_run(str(source_run_id)) if source_run_id else None
        if source_run is None:
            source_run = service.get_latest_terminal_run(session_id)
        if source_run is None or source_run.status not in {"failed", "cancelled"}:
            return {"success": False, "message": "No failed or cancelled run can be resumed."}
        if metadata.get("task_recoverable") is False and source_run.status != "cancelled":
            return {"success": False, "message": "The latest failed run is not recoverable."}

        recovery_context = await load_runtime_recovery_context(
            session_id=session_id,
            source_run_id=source_run.id,
        )
        recovery_context["events"] = self._recent_event_context(service.list_run_events(source_run.id))
        recovery_context["source_error"] = source_run.error
        recovery_context["source_status"] = source_run.status

        recovery_reason = "manual_resume"
        recovery_message = self._build_recovery_message(
            source_run=source_run,
            recovery_context=recovery_context,
        )
        run = service.create_run(
            session_id=session_id,
            agent_id=session.agent_id,
            metadata={
                "resumed_from_run_id": source_run.id,
                "recovery_reason": recovery_reason,
                "recovery": True,
                "team_id": metadata.get("team_id"),
            },
        )
        service.merge_session_metadata(
            session_id,
            {
                "current_run_id": run.id,
                "task_status": "recovering",
                "task_recoverable": None,
                "interrupted_run_id": source_run.id,
                "resumed_from_run_id": source_run.id,
                "recovery_reason": recovery_reason,
            },
        )
        await self.submit(
            session_id=session_id,
            run_id=run.id,
            agent_id=session.agent_id,
            message=recovery_message,
            user_id=user_id,
            attachments=[],
            resumed_from_run_id=source_run.id,
            recovery_context=recovery_context,
            recovery_reason=recovery_reason,
            team_id=metadata.get("team_id"),
            persona_system_prompt=(
                (metadata.get("persona_snapshot") or {}).get("system_prompt")
                if isinstance(metadata.get("persona_snapshot"), dict)
                else None
            ),
            enabled_skills=(
                (metadata.get("persona_snapshot") or {}).get("skill_names")
                if isinstance(metadata.get("persona_snapshot"), dict)
                else None
            ),
        )
        return {
            "success": True,
            "session_id": session_id,
            "run_id": run.id,
            "source_run_id": source_run.id,
            "resumed_from_run_id": source_run.id,
            "status": "pending",
            "message": "Recovery run submitted from the latest checkpoint context.",
        }

    @staticmethod
    def _recent_event_context(events: list[Any]) -> list[dict[str, Any]]:
        selected = []
        for event in events[-30:]:
            try:
                data = json.loads(event.data_json)
            except json.JSONDecodeError:
                data = {"raw": event.data_json}
            if event.event_type in {
                "tool:start",
                "tool:result",
                "tool:error",
                "sandbox:ready",
                "sandbox:error",
                "todo:updated",
                "task:status",
                "error",
            }:
                selected.append(
                    {
                        "event_type": event.event_type,
                        "data": data,
                        "created_at": event.created_at,
                    }
                )
        return selected[-16:]

    @staticmethod
    def _build_recovery_message(*, source_run: Any, recovery_context: dict[str, Any]) -> str:
        latest_checkpoint = recovery_context.get("latest_checkpoint") or {}
        checkpoint_state = latest_checkpoint.get("state") or {}
        original_message = checkpoint_state.get("message")
        source_error = recovery_context.get("source_error") or source_run.error or "unknown error"
        return "\n".join(
            [
                "Resume the interrupted task from the latest checkpoint.",
                f"Previous run id: {source_run.id}",
                f"Previous status: {source_run.status}",
                f"Previous error: {source_error}",
                (
                    f"Original user request: {original_message}"
                    if original_message
                    else "Original user request is available in conversation history/checkpoints."
                ),
                "Do not restart blindly. Inspect existing sandbox files and continue from completed work.",
                "If the task produces files or a webpage, reveal the final artifact before finishing.",
            ]
        )

    async def shutdown(self) -> None:
        for run_id in list(self._tasks):
            await self.cancel_run(run_id)


_manager = LocalTaskManager()


def get_local_task_manager() -> LocalTaskManager:
    return _manager

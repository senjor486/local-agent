from __future__ import annotations

import os
import posixpath
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from src.kernel.config import settings


class SandboxRuntimeError(Exception):
    pass


def sandbox_allowed_commands() -> set[str]:
    raw = str(getattr(settings, "LOCAL_SANDBOX_ALLOWED_COMMANDS", "") or "")
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def _max_output() -> int:
    return max(1000, int(settings.LOCAL_SANDBOX_COMMAND_MAX_OUTPUT_CHARS))


def _truncate(value: str) -> str:
    limit = _max_output()
    if len(value) <= limit:
        return value
    return value[:limit] + f"\n...[truncated to {limit} chars]"


def _response_output(response: Any) -> str:
    return str(getattr(response, "output", "") or "")


def _response_exit_code(response: Any) -> int:
    try:
        return int(getattr(response, "exit_code", -1))
    except (TypeError, ValueError):
        return -1


def _download_content(response: Any) -> bytes | None:
    if getattr(response, "error", None):
        return None
    content = getattr(response, "content", None)
    if content is None:
        return None
    if isinstance(content, bytes):
        return content
    return str(content).encode("utf-8")


@dataclass
class SandboxRuntime:
    kind: str
    sandbox_id: str
    work_dir: str
    isolation: str
    local_root: Path | None = None
    backend: Any | None = None

    @classmethod
    def local(cls, *, sandbox_id: str, root: Path, work_dir: str, isolation: str) -> "SandboxRuntime":
        return cls(
            kind="local",
            sandbox_id=sandbox_id,
            work_dir=work_dir,
            isolation=isolation,
            local_root=root.resolve(),
        )

    @classmethod
    def remote(cls, *, backend: Any, work_dir: str, platform: str) -> "SandboxRuntime":
        raw_backend = getattr(backend, "default", backend)
        return cls(
            kind="remote",
            sandbox_id=str(getattr(raw_backend, "id", "unknown")),
            work_dir=work_dir.rstrip("/") or "/",
            isolation=f"remote {platform} sandbox",
            backend=raw_backend,
        )

    def to_context(self) -> dict[str, Any]:
        context = {
            "sandbox_runtime": self,
            "sandbox_backend_kind": self.kind,
            "sandbox_id": self.sandbox_id,
            "work_dir": self.work_dir,
            "sandbox_isolation": self.isolation,
            "sandbox_command_enabled": bool(settings.LOCAL_SANDBOX_COMMAND_ENABLED),
            "sandbox_command_timeout_seconds": settings.LOCAL_SANDBOX_COMMAND_TIMEOUT_SECONDS,
            "sandbox_command_max_output_chars": settings.LOCAL_SANDBOX_COMMAND_MAX_OUTPUT_CHARS,
            "sandbox_allowed_commands": settings.LOCAL_SANDBOX_ALLOWED_COMMANDS,
        }
        if self.local_root is not None:
            context["sandbox_root"] = str(self.local_root)
        return context

    def _safe_local_path(self, raw_path: str) -> Path:
        if self.local_root is None:
            raise SandboxRuntimeError("No local sandbox root is active.")
        rel_path = str(raw_path or ".").strip().lstrip("/\\")
        target = (self.local_root / rel_path).resolve()
        if target != self.local_root and self.local_root not in target.parents:
            raise SandboxRuntimeError("Sandbox path must stay inside the sandbox work_dir.")
        return target

    def _safe_remote_path(self, raw_path: str) -> str:
        raw = str(raw_path or ".").strip().replace("\\", "/")
        if not raw or raw == ".":
            target = self.work_dir
        elif raw.startswith("/"):
            target = posixpath.normpath(raw)
        else:
            target = posixpath.normpath(posixpath.join(self.work_dir, raw))
        work_dir = self.work_dir.rstrip("/") or "/"
        if target != work_dir and not target.startswith(work_dir + "/"):
            raise SandboxRuntimeError("Sandbox path must stay inside the sandbox work_dir.")
        return target

    def _check_command(self, raw_command: str) -> list[str]:
        if not bool(getattr(settings, "LOCAL_SANDBOX_COMMAND_ENABLED", True)):
            raise SandboxRuntimeError("Sandbox command execution is disabled.")
        try:
            command = shlex.split(raw_command)
        except ValueError as exc:
            raise SandboxRuntimeError(f"Invalid command syntax: {exc}") from exc
        if not command:
            raise SandboxRuntimeError("Missing command.")
        executable = Path(command[0]).name.lower()
        allowed = sandbox_allowed_commands()
        if executable not in allowed:
            raise SandboxRuntimeError(
                f"Command '{executable}' is not allowed. Allowed commands: {', '.join(sorted(allowed))}"
            )
        return command

    async def status(self) -> str:
        return "\n".join(
            [
                "SearchAgent sandbox is active.",
                f"- sandbox_id: {self.sandbox_id}",
                f"- work_dir: {self.work_dir}",
                f"- backend: {self.kind}",
                f"- isolation: {self.isolation}",
            ]
        )

    async def list_files(self, raw_path: str, limit: int) -> str:
        limit = max(1, min(limit, 200))
        if self.kind == "local":
            path = self._safe_local_path(raw_path)
            if not path.exists():
                return f"Path not found in sandbox: {raw_path or '.'}"
            if path.is_file():
                return f"- {path.name} file {path.stat().st_size} bytes"
            assert self.local_root is not None
            lines = []
            for child in sorted(path.iterdir(), key=lambda item: (item.is_file(), item.name.lower()))[:limit]:
                rel = child.relative_to(self.local_root)
                kind = "dir" if child.is_dir() else "file"
                size = "" if child.is_dir() else f" {child.stat().st_size} bytes"
                lines.append(f"- {rel} {kind}{size}")
            return "\n".join(lines) if lines else "Sandbox directory is empty."

        remote_path = self._safe_remote_path(raw_path)
        command = (
            f"find {shlex.quote(remote_path)} -maxdepth 1 -mindepth 1 "
            r"-printf '%P\t%y\t%s\n' | head -n "
            f"{limit}"
        )
        response = await self.backend.aexecute(command, timeout=20)
        if _response_exit_code(response) != 0:
            return f"Path not found in sandbox: {raw_path or '.'}\n{_response_output(response)}"
        lines = []
        for row in _response_output(response).splitlines():
            parts = row.split("\t")
            if len(parts) < 3:
                continue
            kind = "dir" if parts[1] == "d" else "file"
            size = "" if kind == "dir" else f" {parts[2]} bytes"
            lines.append(f"- {parts[0]} {kind}{size}")
        return "\n".join(lines) if lines else "Sandbox directory is empty."

    async def read_file(self, raw_path: str, max_chars: int) -> str:
        max_chars = max(1, min(max_chars, 20000))
        if self.kind == "local":
            path = self._safe_local_path(raw_path)
            if not path.exists() or not path.is_file():
                return f"Sandbox file not found: {raw_path}"
            return path.read_text(encoding="utf-8", errors="ignore")[:max_chars]

        remote_path = self._safe_remote_path(raw_path)
        responses = await self.backend.adownload_files([remote_path])
        content = _download_content(responses[0]) if responses else None
        if content is None:
            return f"Sandbox file not found: {raw_path}"
        return content.decode("utf-8", errors="ignore")[:max_chars]

    async def write_file(self, raw_path: str, content: str) -> str:
        if not str(raw_path or "").strip():
            raise SandboxRuntimeError("Missing file path.")
        if self.kind == "local":
            path = self._safe_local_path(raw_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            assert self.local_root is not None
            return f"Wrote sandbox file: {path.relative_to(self.local_root)} ({len(content)} chars)"

        remote_path = self._safe_remote_path(raw_path)
        responses = await self.backend.aupload_files([(remote_path, content.encode("utf-8"))])
        error = getattr(responses[0], "error", None) if responses else "upload_failed"
        if error:
            raise SandboxRuntimeError(f"Failed to write sandbox file: {error}")
        return f"Wrote sandbox file: {posixpath.relpath(remote_path, self.work_dir)} ({len(content)} chars)"

    async def mkdir(self, raw_path: str, parents: bool = True) -> str:
        if not str(raw_path or "").strip():
            raise SandboxRuntimeError("Missing directory path.")
        if self.kind == "local":
            path = self._safe_local_path(raw_path)
            path.mkdir(parents=parents, exist_ok=parents)
            assert self.local_root is not None
            return f"Created sandbox directory: {path.relative_to(self.local_root)}"

        remote_path = self._safe_remote_path(raw_path)
        flag = "-p " if parents else ""
        response = await self.backend.aexecute(
            f"mkdir {flag}{shlex.quote(remote_path)}",
            timeout=20,
        )
        if _response_exit_code(response) != 0:
            raise SandboxRuntimeError(_response_output(response) or "mkdir failed")
        return f"Created sandbox directory: {posixpath.relpath(remote_path, self.work_dir)}"

    async def execute(self, raw_command: str, raw_cwd: str, timeout_seconds: int) -> str:
        command = self._check_command(raw_command)
        timeout = max(1, min(int(timeout_seconds), int(settings.LOCAL_SANDBOX_COMMAND_TIMEOUT_SECONDS)))

        if self.kind == "local":
            cwd = self._safe_local_path(raw_cwd or ".")
            if not cwd.exists() or not cwd.is_dir():
                raise SandboxRuntimeError("cwd must be an existing directory inside the sandbox.")
            try:
                completed = subprocess.run(
                    command,
                    cwd=str(cwd),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    shell=False,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise SandboxRuntimeError(f"Command timed out after {timeout}s: {raw_command}") from exc
            except OSError as exc:
                raise SandboxRuntimeError(f"Command failed to start: {exc}") from exc
            output = "\n".join(
                part
                for part in (
                    f"exit_code: {completed.returncode}",
                    "stdout:",
                    completed.stdout.strip(),
                    "stderr:",
                    completed.stderr.strip(),
                )
                if part != ""
            )
            return _truncate(output)

        cwd = self._safe_remote_path(raw_cwd or ".")
        safe_command = shlex.join(command)
        response = await self.backend.aexecute(
            f"cd {shlex.quote(cwd)} && {safe_command}",
            timeout=timeout,
        )
        output = "\n".join(
            part
            for part in (
                f"exit_code: {_response_exit_code(response)}",
                "output:",
                _response_output(response).strip(),
            )
            if part != ""
        )
        return _truncate(output)

    async def search_files(self, query: str, raw_path: str, limit: int) -> str:
        if not query:
            raise SandboxRuntimeError("Missing query.")
        limit = max(1, min(limit, 200))
        if self.kind == "local":
            search_root = self._safe_local_path(raw_path or ".")
            if not search_root.exists():
                return f"Sandbox path not found: {raw_path}"
            assert self.local_root is not None
            files = [search_root] if search_root.is_file() else search_root.rglob("*")
            lowered_query = query.lower()
            matches = []
            for file_path in files:
                if len(matches) >= limit:
                    break
                if not file_path.is_file():
                    continue
                try:
                    text = file_path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for line_no, line in enumerate(text.splitlines(), start=1):
                    if lowered_query in line.lower():
                        matches.append(f"- {file_path.relative_to(self.local_root)}:{line_no}: {line.strip()[:220]}")
                        break
            if not matches:
                return f"No sandbox file matches for query: {query}"
            return "\n".join([f"Sandbox file matches for: {query}", *matches])

        remote_path = self._safe_remote_path(raw_path or ".")
        command = (
            f"grep -RIn --exclude-dir=.git --exclude-dir=node_modules "
            f"{shlex.quote(query)} {shlex.quote(remote_path)} | head -n {limit}"
        )
        response = await self.backend.aexecute(command, timeout=20)
        output = _response_output(response).strip()
        if not output:
            return f"No sandbox file matches for query: {query}"
        return _truncate("\n".join([f"Sandbox file matches for: {query}", output]))

    async def materialize_project(self, raw_project_path: str) -> Path:
        if self.kind == "local":
            path = self._safe_local_path(raw_project_path or ".")
            if not path.exists() or not path.is_dir():
                raise SandboxRuntimeError(f"Project directory not found: {raw_project_path}")
            return path

        remote_project = self._safe_remote_path(raw_project_path or ".")
        response = await self.backend.aexecute(
            f"find {shlex.quote(remote_project)} -type f | head -n 240",
            timeout=30,
        )
        if _response_exit_code(response) != 0:
            raise SandboxRuntimeError(_response_output(response) or "Project directory not found.")
        remote_files = [line.strip() for line in _response_output(response).splitlines() if line.strip()]
        if not remote_files:
            raise SandboxRuntimeError("Project directory has no files.")

        cache_root = settings.project_root / "workspace" / "artifact_cache" / uuid4().hex
        cache_project = cache_root / (posixpath.basename(remote_project.rstrip("/")) or "project")
        cache_project.mkdir(parents=True, exist_ok=True)

        for index in range(0, len(remote_files), 50):
            batch = remote_files[index : index + 50]
            responses = await self.backend.adownload_files(batch)
            for remote_file, download in zip(batch, responses, strict=False):
                content = _download_content(download)
                if content is None:
                    continue
                rel = posixpath.relpath(remote_file, remote_project)
                if rel.startswith("../"):
                    continue
                local_file = (cache_project / rel.replace("/", os.sep)).resolve()
                if cache_project not in local_file.parents and local_file != cache_project:
                    continue
                local_file.parent.mkdir(parents=True, exist_ok=True)
                local_file.write_bytes(content)
        return cache_project


def get_sandbox_runtime(context: dict[str, Any]) -> SandboxRuntime:
    runtime = context.get("sandbox_runtime")
    if isinstance(runtime, SandboxRuntime):
        return runtime

    raw_root = str(context.get("sandbox_root") or "").strip()
    if not raw_root:
        raise SandboxRuntimeError("No sandbox is active for this run.")
    root = Path(raw_root).resolve()
    if not root.exists():
        raise SandboxRuntimeError("Sandbox root does not exist.")
    return SandboxRuntime.local(
        sandbox_id=str(context.get("sandbox_id") or "local"),
        root=root,
        work_dir=str(context.get("work_dir") or root),
        isolation=str(context.get("sandbox_isolation") or "local filesystem boundary"),
    )

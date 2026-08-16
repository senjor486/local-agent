from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from src.kernel.config import settings


@dataclass(frozen=True)
class LocalSandbox:
    sandbox_id: str
    root: Path
    work_dir: str
    isolation: str = "local_filesystem_boundary"


def _safe_segment(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]+", "-", value.strip())[:80].strip("-")
    return cleaned or "default"


def prepare_local_search_sandbox(*, user_id: str, session_id: str) -> LocalSandbox:
    """Create a project-local sandbox workspace for local SearchAgent runs.

    This is a filesystem boundary for safe file tools, not a process/container isolation layer.
    Real Daytona/E2B sandboxing remains available through the DeepAgents SearchAgent path.
    """
    root = (
        settings.project_root
        / "workspace"
        / "sandboxes"
        / _safe_segment(user_id)
        / _safe_segment(session_id)
    ).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return LocalSandbox(
        sandbox_id=f"local-{_safe_segment(user_id)}-{_safe_segment(session_id)}",
        root=root,
        work_dir=str(root),
    )

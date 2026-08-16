from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any
from uuid import uuid4

from src.infra.storage.local_mongo import get_local_mongo_store
from src.infra.utils.datetime import utc_now


MAX_ARTIFACT_FILES = 240
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", ".pytest_cache"}
ENTRY_CANDIDATES = ("index.html", "src/index.html", "public/index.html")


class ArtifactError(Exception):
    pass


def _strip_mongo_id(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if not doc:
        return None
    doc = dict(doc)
    doc.pop("_id", None)
    return doc


def _safe_child(root: Path, raw_path: str) -> Path:
    target = (root / raw_path.strip().lstrip("/\\")).resolve()
    if target != root and root not in target.parents:
        raise ArtifactError("Path must stay inside the artifact project.")
    return target


def _file_info(project_root: Path, file_path: Path) -> dict[str, Any]:
    rel = file_path.relative_to(project_root).as_posix()
    content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    return {
        "path": rel,
        "size": file_path.stat().st_size,
        "content_type": content_type,
    }


def _list_project_files(project_root: Path) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    for file_path in sorted(project_root.rglob("*")):
        if len(files) >= MAX_ARTIFACT_FILES:
            break
        if not file_path.is_file():
            continue
        if any(part in SKIP_DIRS for part in file_path.relative_to(project_root).parts):
            continue
        files.append(_file_info(project_root, file_path))
    return files


def _detect_entry(project_root: Path) -> str | None:
    for candidate in ENTRY_CANDIDATES:
        if (project_root / candidate).is_file():
            return candidate
    html_files = sorted(project_root.glob("*.html"))
    if html_files:
        return html_files[0].name
    return None


class LocalArtifactService:
    def __init__(self) -> None:
        self.store = get_local_mongo_store()

    @property
    def artifacts(self):
        return self.store.collection("local_artifacts")

    def create_project(
        self,
        *,
        user_id: str,
        session_id: str,
        run_id: str,
        sandbox_root: str,
        project_path: str,
        name: str | None = None,
        description: str | None = None,
        template: str | None = None,
    ) -> dict[str, Any]:
        sandbox = Path(sandbox_root).resolve()
        if not sandbox.exists() or not sandbox.is_dir():
            raise ArtifactError("Sandbox root does not exist.")

        project_root = _safe_child(sandbox, project_path)
        if not project_root.exists() or not project_root.is_dir():
            raise ArtifactError(f"Project directory not found: {project_path}")

        files = _list_project_files(project_root)
        if not files:
            raise ArtifactError("Project directory has no files.")

        entry = _detect_entry(project_root)
        artifact_id = uuid4().hex
        now = utc_now().isoformat()
        doc = {
            "id": artifact_id,
            "kind": "project",
            "user_id": user_id,
            "session_id": session_id,
            "run_id": run_id,
            "name": name or project_root.name,
            "description": description or "",
            "template": template or ("static" if entry else "folder"),
            "sandbox_root": str(sandbox),
            "project_root": str(project_root),
            "entry": entry,
            "files": files,
            "created_at": now,
            "updated_at": now,
        }
        self.artifacts.insert_one({**doc, "_id": artifact_id})
        return doc

    def get_for_user(self, artifact_id: str, user_id: str) -> dict[str, Any] | None:
        return _strip_mongo_id(self.artifacts.find_one({"id": artifact_id, "user_id": user_id}))

    def get_public(self, artifact_id: str) -> dict[str, Any] | None:
        return _strip_mongo_id(self.artifacts.find_one({"id": artifact_id}))

    def resolve_file(self, artifact: dict[str, Any], raw_path: str | None = None) -> Path:
        project_root = Path(str(artifact["project_root"])).resolve()
        selected = raw_path or artifact.get("entry") or ""
        if not selected:
            raise ArtifactError("Artifact has no preview entry.")
        target = _safe_child(project_root, selected)
        if target.is_dir():
            entry = _detect_entry(target)
            if not entry:
                raise ArtifactError("Directory has no index.html entry.")
            target = _safe_child(target, entry)
        if not target.exists() or not target.is_file():
            raise ArtifactError("Artifact file not found.")
        return target

    def resolve_project_root(self, artifact: dict[str, Any]) -> Path:
        project_root = Path(str(artifact["project_root"])).resolve()
        if not project_root.exists() or not project_root.is_dir():
            raise ArtifactError("Artifact project not found.")
        return project_root

    def iter_project_files(self, artifact: dict[str, Any]) -> list[tuple[str, Path]]:
        project_root = self.resolve_project_root(artifact)
        files: list[tuple[str, Path]] = []
        for file_info in artifact.get("files") or []:
            rel = str(file_info.get("path") or "").strip()
            if not rel:
                continue
            try:
                file_path = _safe_child(project_root, rel)
            except ArtifactError:
                continue
            if file_path.is_file():
                files.append((rel.replace("\\", "/"), file_path))
        if files:
            return files
        return [
            (item["path"], _safe_child(project_root, item["path"]))
            for item in _list_project_files(project_root)
        ]

    def download_filename(self, artifact: dict[str, Any]) -> str:
        raw_name = str(artifact.get("name") or artifact.get("id") or "project").strip()
        safe_name = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in raw_name)
        safe_name = safe_name.strip(".-") or "project"
        return f"{safe_name}.zip"


_service = LocalArtifactService()


def get_local_artifact_service() -> LocalArtifactService:
    return _service

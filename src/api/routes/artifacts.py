from __future__ import annotations

import io
import zipfile
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, StreamingResponse

from src.api.deps.auth import require_current_user
from src.infra.auth import UserRecord
from src.infra.local_artifacts import ArtifactError, get_local_artifact_service


router = APIRouter(prefix="/api/artifacts", tags=["artifacts"])


@router.get("/{artifact_id}")
async def get_artifact(
    artifact_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> dict:
    artifact = get_local_artifact_service().get_for_user(artifact_id, current_user.id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    return {
        **artifact,
        "preview_url": f"/api/artifacts/{artifact_id}/preview/",
        "download_url": f"/api/artifacts/{artifact_id}/download.zip",
    }


@router.get("/{artifact_id}/download.zip")
async def download_artifact_zip(
    artifact_id: str,
    current_user: UserRecord = Depends(require_current_user),
) -> StreamingResponse:
    service = get_local_artifact_service()
    artifact = service.get_for_user(artifact_id, current_user.id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    try:
        files = service.iter_project_files(artifact)
    except ArtifactError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not files:
        raise HTTPException(status_code=404, detail="Artifact has no downloadable files")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        for rel_path, file_path in files:
            archive.write(file_path, arcname=rel_path)
    buffer.seek(0)

    filename = service.download_filename(artifact)
    ascii_filename = quote(filename)
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{ascii_filename}",
    }
    return StreamingResponse(buffer, media_type="application/zip", headers=headers)


@router.get("/{artifact_id}/preview/")
async def preview_artifact_entry(
    artifact_id: str,
) -> FileResponse:
    return await preview_artifact_file(artifact_id, "")


@router.get("/{artifact_id}/preview/{path:path}")
async def preview_artifact_file(
    artifact_id: str,
    path: str,
) -> FileResponse:
    service = get_local_artifact_service()
    artifact = service.get_public(artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    try:
        file_path = service.resolve_file(artifact, path or None)
    except ArtifactError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(file_path)

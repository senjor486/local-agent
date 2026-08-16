from __future__ import annotations

from pathlib import Path

from src.infra.local_artifacts import LocalArtifactService


def test_artifact_download_name_is_safe(tmp_path: Path) -> None:
    service = LocalArtifactService()
    assert service.download_filename({"name": "../my project"}) == "my-project.zip"


def test_artifact_file_listing_stays_inside_project(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "index.html").write_text("<h1>ok</h1>", encoding="utf-8")
    (project / "app.js").write_text("console.log('ok')", encoding="utf-8")
    service = LocalArtifactService()
    artifact = {"project_root": str(project), "files": [{"path": "index.html"}, {"path": "app.js"}]}
    files = service.iter_project_files(artifact)
    assert [item[0] for item in files] == ["index.html", "app.js"]

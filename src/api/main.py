from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from src.api.routes.auth import router as auth_router
from src.api.routes.artifacts import router as artifacts_router
from src.api.routes.admin_mcp import router as admin_mcp_router
from src.api.routes.chat import router as chat_router
from src.api.routes.health import router as health_router
from src.api.routes.projects import router as projects_router
from src.api.routes.persona_preset import router as persona_preset_router
from src.api.routes.sessions import router as session_router
from src.api.routes.settings import router as settings_router
from src.api.routes.teams import router as teams_router
from src.infra.auth.service import get_auth_service
from src.infra.role.storage import RoleStorage
from src.infra.session.service import get_session_service
from src.infra.tool.builtin import register_builtin_tools
from src.kernel.config import settings
from src.infra.logging import get_logger


logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Initialize persistent services and built-in tools once per app lifespan."""
    session_service = get_session_service()
    session_service.initialize()
    reconciled = session_service.reconcile_interrupted_active_runs()
    if reconciled:
        logger.warning("Reconciled %s interrupted local run(s) on startup", reconciled)
    try:
        await RoleStorage().init_default_roles()
    except Exception as exc:
        logger.warning("Role initialization failed; permissions may be unavailable: %s", exc)
    register_builtin_tools()
    get_auth_service().ensure_default_user()
    yield


def _load_optional_router(module_name: str, router_name: str = "router"):
    try:
        module = __import__(module_name, fromlist=[router_name])
        return getattr(module, router_name)
    except ModuleNotFoundError:
        return None


def create_app() -> FastAPI:
    app = FastAPI(title=settings.APP_NAME, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(session_router)
    app.include_router(projects_router)
    app.include_router(persona_preset_router)
    app.include_router(chat_router)
    app.include_router(settings_router)
    app.include_router(teams_router)
    app.include_router(artifacts_router)
    app.include_router(admin_mcp_router)

    human_router = _load_optional_router("src.api.routes.human")
    if human_router is not None:
        app.include_router(human_router, prefix="/human")

    upload_router = _load_optional_router("src.api.routes.upload")
    if upload_router is not None:
        app.include_router(upload_router, prefix="/api/upload")

    frontend_dir = settings.frontend_dir

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(frontend_dir / "index.html")

    @app.get("/app.js", include_in_schema=False)
    async def app_js() -> FileResponse:
        return FileResponse(frontend_dir / "app.js")

    @app.get("/styles.css", include_in_schema=False)
    async def styles() -> FileResponse:
        return FileResponse(frontend_dir / "styles.css")

    return app


app = create_app()


def run() -> None:
    uvicorn.run(
        "src.api.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
    )


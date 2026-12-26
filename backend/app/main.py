"""FastAPI application factory and composition root."""

from contextlib import asynccontextmanager
import logging
import secrets
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from backend.app.api.routes.admin import router as admin_router
from backend.app.api.routes.auth import router as auth_router
from backend.app.api.routes.claims import router as claims_router
from backend.app.api.routes.adjudication import router as adjudication_router
from backend.app.api.routes.core_system import router as core_system_router
from backend.app.api.routes.health import router as health_router
from backend.app.api.routes.jobs import router as jobs_router
from backend.app.core.config import Settings, get_settings
from backend.app.core.auth import LoginFailureLimiter, bootstrap_configured_users
from backend.app.db.session import get_engine, get_session_factory, initialize_database
from backend.app.modules.core_system.service import recover_interrupted_submissions
from backend.app.modules.core_system.soap_client import CoreSoapClient

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or get_settings()
    core_client = CoreSoapClient(
        endpoint_url=resolved_settings.soap_endpoint_url,
        username=resolved_settings.soap_username,
        password=(
            resolved_settings.soap_password.get_secret_value()
            if resolved_settings.soap_password is not None
            else ""
        ),
        timeout_seconds=resolved_settings.soap_timeout_seconds,
        max_retries=resolved_settings.soap_max_retries,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        application.state.ready = False
        initialize_database(application.state.settings)
        with get_session_factory(
            application.state.settings.database_url
        )() as database_session:
            bootstrap_configured_users(database_session, application.state.settings)
            recover_interrupted_submissions(database_session)
        application.state.ready = True
        try:
            yield
        finally:
            application.state.ready = False
            core_client.close()

    production = resolved_settings.app_environment == "production"
    application = FastAPI(
        title="Starr Health Claims Copilot",
        version="0.2.0",
        description="Claim document ingestion and extraction APIs.",
        debug=False,
        docs_url=None if production else "/docs",
        redoc_url=None if production else "/redoc",
        openapi_url=None if production else "/openapi.json",
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    application.state.core_soap_client = core_client
    application.state.auth_signing_key = secrets.token_urlsafe(48)
    application.state.login_failure_limiter = LoginFailureLimiter()
    application.state.ready = False
    application.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=resolved_settings.trusted_host_list,
    )
    if resolved_settings.cors_origin_list:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=resolved_settings.cors_origin_list,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
            allow_headers=["Content-Type", "X-CSRF-Token"],
            max_age=600,
        )

    @application.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        if resolved_settings.auth_cookie_secure:
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    @application.exception_handler(RequestValidationError)
    async def handle_request_validation_error(
        _request: Request,
        error: RequestValidationError,
    ) -> JSONResponse:
        safe_errors = [
            {
                "loc": item.get("loc", ()),
                "msg": item.get("msg", "Invalid value"),
                "type": item.get("type", "value_error"),
            }
            for item in error.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": safe_errors})

    @application.exception_handler(Exception)
    async def handle_unexpected_error(
        request: Request,
        error: Exception,
    ) -> JSONResponse:
        route = request.scope.get("route")
        logger.error(
            "unhandled_request_error",
            extra={
                "method": request.method,
                "route": getattr(route, "path", "unmatched"),
                "error_type": type(error).__name__,
            },
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"},
        )

    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(admin_router)
    application.include_router(claims_router)
    application.include_router(jobs_router)
    application.include_router(adjudication_router)
    application.include_router(core_system_router)
    frontend_index = resolved_settings.frontend_dist_dir / "index.html"
    assets_dir = resolved_settings.frontend_dist_dir / "assets"
    if frontend_index.is_file() and assets_dir.is_dir():
        application.mount(
            "/assets",
            StaticFiles(directory=assets_dir),
            name="frontend-assets",
        )

        @application.get("/", include_in_schema=False)
        def get_frontend() -> FileResponse:
            return FileResponse(frontend_index)

        @application.get("/{frontend_path:path}", include_in_schema=False)
        def frontend_fallback(frontend_path: str) -> FileResponse:
            if frontend_path in {"api", "assets", "health", "readyz"} or frontend_path.startswith(
                ("api/", "assets/")
            ):
                raise HTTPException(status_code=404, detail="Not found")
            return FileResponse(frontend_index)
    return application


app = create_app()

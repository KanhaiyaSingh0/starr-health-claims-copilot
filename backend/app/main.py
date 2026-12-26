"""FastAPI application entry point."""

from fastapi import FastAPI

from backend.app.api.routes.health import router as health_router

app = FastAPI(
    title="Starr Health Claims Copilot",
    version="0.1.0",
    description="Initial API scaffold for health claims adjudication.",
)

app.include_router(health_router)

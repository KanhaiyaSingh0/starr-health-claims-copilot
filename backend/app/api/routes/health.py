"""Application health route."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.core.object_storage import ObjectStorageError, check_bucket_access
from backend.app.db.session import get_engine

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: Literal["ok", "ready"]


@router.get("/health", response_model=HealthResponse)
def get_health() -> HealthResponse:
    """Report that the API process is responsive."""
    return HealthResponse(status="ok")


@router.get("/readyz", response_model=HealthResponse)
def get_readiness(request: Request) -> HealthResponse:
    """Confirm startup completed and the configured database is reachable."""
    if not request.app.state.ready:
        raise HTTPException(status_code=503, detail="Service is not ready")
    try:
        with get_engine(request.app.state.settings.database_url).connect() as connection:
            connection.execute(text("SELECT 1"))
        if request.app.state.settings.object_storage_backend == "s3":
            check_bucket_access(request.app.state.settings)
    except (SQLAlchemyError, ObjectStorageError) as error:
        raise HTTPException(status_code=503, detail="Service is not ready") from error
    return HealthResponse(status="ready")

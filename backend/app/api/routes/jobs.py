"""Processing job status API."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.app.core.auth import require_officer
from backend.app.db.models import ProcessingJob
from backend.app.db.session import get_db
from backend.app.schemas.claims import JobResponse

router = APIRouter(
    prefix="/api",
    tags=["jobs"],
    dependencies=[Depends(require_officer)],
)


@router.get(
    "/jobs/{job_id}",
    response_model=JobResponse,
    summary="Retrieve processing status and progress",
)
def get_job(job_id: str, db: Session = Depends(get_db)) -> JobResponse:
    job = db.get(ProcessingJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Processing job not found")
    return JobResponse(
        job_id=job.id,
        claim_id=job.claim_id,
        status=job.status,
        progress=job.progress,
        total_documents=job.total_documents,
        processed_documents=job.processed_documents,
        attempt_count=job.attempt_count,
        error_message=job.error_message,
        errors=job.errors,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )

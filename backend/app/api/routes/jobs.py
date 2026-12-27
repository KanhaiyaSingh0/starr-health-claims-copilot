"""Processing job status and recovery API."""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.core.auth import require_officer
from backend.app.core.config import Settings, get_app_settings
from backend.app.db.models import Claim, Document, ProcessingJob
from backend.app.db.session import get_db
from backend.app.modules.document_ingestion.capacity import reserve_processing_slot
from backend.app.modules.document_ingestion.processing import process_job
from backend.app.schemas.claims import JobResponse

router = APIRouter(
    prefix="/api",
    tags=["jobs"],
    dependencies=[Depends(require_officer)],
)
_STALE_JOB_AGE = timedelta(minutes=5)


def _job_response(job: ProcessingJob) -> JobResponse:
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


@router.get(
    "/jobs/{job_id}",
    response_model=JobResponse,
    summary="Retrieve processing status and progress",
)
def get_job(job_id: str, db: Session = Depends(get_db)) -> JobResponse:
    job = db.get(ProcessingJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Processing job not found")
    return _job_response(job)


@router.post(
    "/claims/{claim_id}/retry-processing",
    response_model=JobResponse,
    summary="Retry a failed or stale claim processing job",
)
def retry_claim_processing(
    claim_id: str,
    background_tasks: BackgroundTasks,
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> JobResponse:
    reservation = reserve_processing_slot()
    if reservation is None:
        raise HTTPException(
            status_code=503,
            detail="Document processing capacity is busy; retry shortly",
            headers={"Retry-After": "5"},
        )

    try:
        claim = db.scalar(
            select(Claim)
            .where(Claim.id == claim_id)
            .options(selectinload(Claim.documents), selectinload(Claim.jobs))
            .with_for_update()
        )
        if claim is None:
            raise HTTPException(status_code=404, detail="Claim not found")
        if not claim.jobs:
            raise HTTPException(status_code=404, detail="Processing job not found")
        job = max(claim.jobs, key=lambda item: (item.created_at, item.id))
        if job.status == "processing":
            updated_at = job.updated_at
            if updated_at.tzinfo is None:
                updated_at = updated_at.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) - updated_at < _STALE_JOB_AGE:
                raise HTTPException(
                    status_code=409,
                    detail="This claim is still processing; retry becomes available after five idle minutes",
                )
        elif job.status != "failed":
            raise HTTPException(
                status_code=409,
                detail=f"Cannot retry a {job.status} processing job",
            )

        job.status = "queued"
        job.progress = 0
        job.processed_documents = 0
        job.error_message = None
        job.errors = []
        claim.status = "queued"
        for document in claim.documents:
            document.status = "queued"
            document.error_message = None
        db.commit()
        db.refresh(job)
        reservation.schedule(background_tasks, process_job, job.id, settings)
        return _job_response(job)
    finally:
        reservation.release()

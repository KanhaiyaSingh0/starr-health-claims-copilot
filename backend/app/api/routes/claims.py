"""Claim upload, listing, detail, and document APIs."""

import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile
from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from backend.app.core.config import Settings, get_app_settings
from backend.app.core.auth import require_officer
from backend.app.db.models import (
    Claim,
    Document,
    ExtractionResult,
    FraudFinding,
    ProcessingJob,
)
from backend.app.db.session import get_db
from backend.app.modules.document_ingestion.capacity import (
    ProcessingSlot,
    reserve_processing_slot,
)
from backend.app.modules.document_ingestion.processing import process_job
from backend.app.modules.document_ingestion.storage import (
    FileValidationError,
    StagedDocument,
    UploadTooLargeError,
    inspect_claim_persistence,
    remove_staged_documents_async,
    store_upload,
)
from backend.app.schemas.claims import (
    ClaimCreated,
    ClaimDetails,
    ClaimSummary,
    DocumentResponse,
    ExtractedField,
    FraudFindingResponse,
    FraudReviewRequest,
)

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/api",
    tags=["claims"],
    dependencies=[Depends(require_officer)],
)
_EXTRACTED_FIELDS = (
    "patient_name",
    "admission_date",
    "discharge_date",
    "diagnosis",
    "total_billed",
    "line_items",
    "hospital_name",
    "patient_age",
    "patient_dob",
    "bill_number",
    "bill_date",
    "treatment_date",
)


def _field_response(result: ExtractionResult) -> ExtractedField:
    return ExtractedField(
        field_name=result.field_name,
        value=result.value,
        source_document_id=result.document_id,
        source_page=result.source_page,
        confidence=result.confidence,
        method=result.method,
    )


def _document_response(document: Document) -> DocumentResponse:
    return DocumentResponse(
        document_id=document.id,
        claim_id=document.claim_id,
        original_filename=document.original_filename,
        content_type=document.content_type,
        file_size=document.file_size,
        status=document.status,
        classification=document.classification,
        classification_confidence=document.classification_confidence,
        processing_attempts=document.processing_attempts,
        error_message=document.error_message,
        created_at=document.created_at,
        updated_at=document.updated_at,
        extractions=[_field_response(result) for result in document.extractions],
    )


def _claim_summary(claim: Claim) -> ClaimSummary:
    return ClaimSummary(
        claim_id=claim.id,
        status=claim.status,
        document_count=len(claim.documents),
        created_at=claim.created_at,
        updated_at=claim.updated_at,
    )


def _claim_details(claim: Claim) -> ClaimDetails:
    by_field: dict[str, list[ExtractedField]] = defaultdict(list)
    documents = sorted(claim.documents, key=lambda document: (document.created_at, document.id))
    for document in documents:
        for result in document.extractions:
            by_field[result.field_name].append(_field_response(result))

    extracted_information = {
        field_name: by_field[field_name] or [ExtractedField(field_name=field_name)]
        for field_name in _EXTRACTED_FIELDS
    }
    summary = _claim_summary(claim)
    return ClaimDetails(
        **summary.model_dump(),
        documents=[_document_response(document) for document in documents],
        extracted_information=extracted_information,
        fraud_findings=[
            FraudFindingResponse(
                finding_id=finding.id,
                fraud_flag=finding.fraud_flag,
                severity=finding.severity,
                explanation=finding.explanation,
                document_references=finding.document_references,
                extracted_values=finding.extracted_values,
                confidence=finding.confidence,
                review_status=finding.review_status,
                officer_outcome=finding.officer_outcome,
                review_note=finding.review_note,
                reviewed_at=finding.reviewed_at,
            )
            for finding in sorted(
                claim.fraud_findings,
                key=lambda item: (item.created_at, item.id),
            )
        ],
    )


async def _stage_uploads(
    files: list[UploadFile],
    claim_id: str,
    settings: Settings,
) -> list[StagedDocument]:
    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required")
    if len(files) > settings.max_upload_files:
        raise HTTPException(
            status_code=413,
            detail=f"A claim may contain at most {settings.max_upload_files} files",
        )

    staged: list[StagedDocument] = []
    try:
        for upload in files:
            try:
                document = await store_upload(upload, claim_id, settings)
            except UploadTooLargeError as error:
                raise HTTPException(status_code=413, detail=str(error)) from error
            except FileValidationError as error:
                raise HTTPException(status_code=400, detail=str(error)) from error

            staged.append(document)
            if sum(item.file_size for item in staged) > settings.max_total_upload_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=(
                        "Combined upload exceeds the "
                        f"{settings.max_total_upload_bytes}-byte size limit"
                    ),
                )

        hashes = [document.sha256 for document in staged]
        if len(hashes) != len(set(hashes)):
            raise HTTPException(
                status_code=409,
                detail="The upload contains duplicate document content",
            )
        return staged
    except HTTPException:
        await remove_staged_documents_async(staged, settings)
        raise
    except asyncio.CancelledError:
        await asyncio.shield(remove_staged_documents_async(staged, settings))
        raise
    except Exception:
        await remove_staged_documents_async(staged, settings)
        raise


async def _create_claim(
    background_tasks: BackgroundTasks,
    files: list[UploadFile],
    settings: Settings,
    db: Session,
    reservation: ProcessingSlot,
) -> ClaimCreated:
    claim_id = str(uuid4())
    staged = await _stage_uploads(files, claim_id, settings)
    job_id = str(uuid4())

    claim = Claim(id=claim_id, status="queued")
    job = ProcessingJob(
        id=job_id,
        claim_id=claim_id,
        status="queued",
        total_documents=len(staged),
    )
    for item in staged:
        claim.documents.append(
            Document(
                id=item.document_id,
                claim_id=claim_id,
                original_filename=item.original_filename,
                content_type=item.content_type,
                file_size=item.file_size,
                sha256=item.sha256,
                storage_path=item.storage_path,
                status="queued",
            )
        )

    try:
        db.add(claim)
        db.add(job)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        try:
            persistence = inspect_claim_persistence(
                db,
                claim_id,
                job_id,
                staged,
            )
        except Exception as verification_error:
            persistence = "incomplete"
            logger.error(
                "claim_persistence_outcome_unknown",
                extra={"error_type": type(verification_error).__name__},
            )
        if persistence == "committed":
            logger.warning("claim_persistence_commit_acknowledgement_lost")
            reservation.schedule(background_tasks, process_job, job_id, settings)
            return ClaimCreated(
                claim_id=claim_id,
                status="queued",
                job_id=job_id,
                document_ids=[item.document_id for item in staged],
                status_url=f"/api/jobs/{job_id}",
            )
        if persistence == "absent":
            await remove_staged_documents_async(staged, settings)
        else:
            logger.error("claim_persistence_outcome_incomplete_objects_preserved")
        logger.warning(
            "duplicate_document_upload_rejected",
            extra={"claim_id": claim_id},
        )
        raise HTTPException(
            status_code=409,
            detail="A duplicate document was included in the upload",
        ) from error
    except Exception as error:
        db.rollback()
        try:
            persistence = inspect_claim_persistence(
                db,
                claim_id,
                job_id,
                staged,
            )
        except Exception as verification_error:
            persistence = "incomplete"
            logger.error(
                "claim_persistence_outcome_unknown",
                extra={"error_type": type(verification_error).__name__},
            )
        if persistence == "committed":
            logger.warning("claim_persistence_commit_acknowledgement_lost")
            reservation.schedule(background_tasks, process_job, job_id, settings)
            return ClaimCreated(
                claim_id=claim_id,
                status="queued",
                job_id=job_id,
                document_ids=[item.document_id for item in staged],
                status_url=f"/api/jobs/{job_id}",
            )
        if persistence == "absent":
            await remove_staged_documents_async(staged, settings)
        else:
            logger.error("claim_persistence_outcome_incomplete_objects_preserved")
        logger.error(
            "claim_upload_persistence_failed",
            extra={"claim_id": claim_id, "error_type": type(error).__name__},
        )
        raise HTTPException(status_code=500, detail="Could not save uploaded claim") from error

    reservation.schedule(background_tasks, process_job, job_id, settings)
    return ClaimCreated(
        claim_id=claim_id,
        status="queued",
        job_id=job_id,
        document_ids=[item.document_id for item in staged],
        status_url=f"/api/jobs/{job_id}",
    )


@router.post(
    "/claims",
    response_model=ClaimCreated,
    status_code=202,
    summary="Upload multiple documents and create a claim",
)
async def create_claim(
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(..., description="PDF, PNG, or JPG files for one claim"),
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> ClaimCreated:
    reservation = reserve_processing_slot()
    if reservation is None:
        raise HTTPException(
            status_code=503,
            detail="Document processing capacity is busy; retry shortly",
            headers={"Retry-After": "5"},
        )
    try:
        return await _create_claim(
            background_tasks,
            files,
            settings,
            db,
            reservation,
        )
    finally:
        reservation.release()


@router.get("/claims", response_model=list[ClaimSummary], summary="List claims")
def list_claims(
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[ClaimSummary]:
    claims = db.scalars(
        select(Claim)
        .options(selectinload(Claim.documents))
        .order_by(desc(Claim.created_at))
        .limit(limit)
    )
    return [_claim_summary(claim) for claim in claims]


@router.get(
    "/claims/{claim_id}",
    response_model=ClaimDetails,
    summary="Retrieve claim details and extracted fields",
)
def get_claim(claim_id: str, db: Session = Depends(get_db)) -> ClaimDetails:
    claim = db.scalar(
        select(Claim)
        .where(Claim.id == claim_id)
        .options(
            selectinload(Claim.documents).selectinload(Document.extractions),
            selectinload(Claim.documents).selectinload(Document.pages),
            selectinload(Claim.fraud_findings),
        )
    )
    if claim is None:
        raise HTTPException(status_code=404, detail="Claim not found")
    return _claim_details(claim)


@router.get(
    "/claims/{claim_id}/documents",
    response_model=list[DocumentResponse],
    summary="List documents associated with a claim",
)
def list_claim_documents(claim_id: str, db: Session = Depends(get_db)) -> list[DocumentResponse]:
    claim = db.get(Claim, claim_id)
    if claim is None:
        raise HTTPException(status_code=404, detail="Claim not found")
    documents = db.scalars(
        select(Document)
        .where(Document.claim_id == claim_id)
        .options(selectinload(Document.extractions))
        .order_by(Document.created_at, Document.id)
    )
    return [_document_response(document) for document in documents]


@router.post(
    "/claims/{claim_id}/fraud-findings/{finding_id}/review",
    response_model=FraudFindingResponse,
    summary="Record an officer's review outcome for a fraud signal",
)
def review_fraud_finding(
    claim_id: str,
    finding_id: str,
    request: FraudReviewRequest,
    db: Session = Depends(get_db),
) -> FraudFindingResponse:
    finding = db.scalar(
        select(FraudFinding).where(
            FraudFinding.id == finding_id,
            FraudFinding.claim_id == claim_id,
        )
    )
    if finding is None:
        raise HTTPException(status_code=404, detail="Fraud finding not found")
    finding.review_status = "reviewed"
    finding.officer_outcome = request.outcome
    finding.review_note = request.review_note
    finding.reviewed_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(finding)
    return FraudFindingResponse(
        finding_id=finding.id,
        fraud_flag=finding.fraud_flag,
        severity=finding.severity,
        explanation=finding.explanation,
        document_references=finding.document_references,
        extracted_values=finding.extracted_values,
        confidence=finding.confidence,
        review_status=finding.review_status,
        officer_outcome=finding.officer_outcome,
        review_note=finding.review_note,
        reviewed_at=finding.reviewed_at,
    )

"""Explicit officer approval and SOAP core-system submission APIs."""

import hashlib
import json
import logging
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from sqlalchemy import desc, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.core.auth import require_officer
from backend.app.core.config import Settings, get_app_settings
from backend.app.db.models import (
    AdjudicationRun,
    Claim,
    CoreDecisionSubmission,
)
from backend.app.db.session import get_db
from backend.app.modules.core_system.schemas import (
    CoreSubmissionStatusResponse,
    OfficerDecisionSubmissionRequest,
)
from backend.app.modules.core_system.service import process_core_submission
from backend.app.modules.core_system.soap_client import CoreSoapClient

logger = logging.getLogger(__name__)
router = APIRouter(
    tags=["core system"],
    dependencies=[Depends(require_officer)],
)


def _get_core_client(request: Request) -> CoreSoapClient:
    return request.app.state.core_soap_client


def _submission_response(
    session: Session,
    submission: CoreDecisionSubmission,
) -> CoreSubmissionStatusResponse:
    adjudication = session.get(AdjudicationRun, submission.adjudication_run_id)
    return CoreSubmissionStatusResponse(
        claim_id=submission.claim_id,
        status=submission.status,
        submission_id=submission.id,
        adjudication_run_id=submission.adjudication_run_id,
        ai_recommendation=adjudication.result if adjudication is not None else None,
        policy_number=submission.policy_number,
        officer_decision=submission.officer_decision,
        officer_payable_amount=submission.officer_payable_amount,
        officer_remarks=submission.officer_remarks,
        officer_confirmed_at=submission.officer_confirmed_at,
        request_id=submission.request_id,
        attempt_count=submission.attempt_count,
        retry_eligible=submission.retry_eligible,
        last_attempt_at=submission.last_attempt_at,
        submitted_at=submission.submitted_at,
        reconciled_at=submission.reconciled_at,
        core_reference_number=submission.core_reference_number,
        core_status=submission.core_status,
        core_response=submission.core_response,
        sanitized_error=submission.sanitized_error,
        created_at=submission.created_at,
        updated_at=submission.updated_at,
    )


@router.post(
    "/api/claims/{claim_id}/core-submissions",
    response_model=CoreSubmissionStatusResponse,
    status_code=202,
    summary="Submit an explicitly officer-confirmed decision to the core system",
)
def submit_core_decision(
    claim_id: str,
    request: OfficerDecisionSubmissionRequest,
    background_tasks: BackgroundTasks,
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
    core_client: CoreSoapClient = Depends(_get_core_client),
) -> CoreSubmissionStatusResponse:
    claim = db.get(Claim, claim_id)
    if claim is None:
        raise HTTPException(status_code=404, detail="Claim not found")
    adjudication = db.get(AdjudicationRun, request.adjudication_run_id)
    if (
        adjudication is None
        or adjudication.endpoint != "claim_adjudication"
        or adjudication.claim_id != claim_id
    ):
        raise HTTPException(
            status_code=422,
            detail="An adjudication run for this claim is required",
        )

    amount = request.payable_amount.quantize(Decimal("0.01"))
    digest_source = {
        "claim_id": claim_id,
        "adjudication_run_id": request.adjudication_run_id,
        "decision": request.decision,
        "payable_amount": format(amount, ".2f"),
        "policy_number": request.policy_number,
        "remarks": request.remarks,
    }
    submission_digest = hashlib.sha256(
        json.dumps(digest_source, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    existing = db.scalar(
        select(CoreDecisionSubmission).where(
            CoreDecisionSubmission.claim_id == claim_id,
            CoreDecisionSubmission.submission_digest == submission_digest,
        )
    )
    if existing is not None:
        return _submission_response(db, existing)

    latest = db.scalar(
        select(CoreDecisionSubmission)
        .where(CoreDecisionSubmission.claim_id == claim_id)
        .order_by(
            desc(CoreDecisionSubmission.created_at),
            desc(CoreDecisionSubmission.id),
        )
        .limit(1)
    )
    if latest is not None and latest.status in {
        "pending",
        "submission_failed",
        "reconciliation_required",
    }:
        raise HTTPException(
            status_code=409,
            detail="Resolve the latest core submission before creating another",
        )
    if (
        latest is not None
        and latest.status == "submitted_successfully"
        and latest.adjudication_run_id == adjudication.id
    ):
        raise HTTPException(
            status_code=409,
            detail="A new adjudication run is required to submit a changed decision",
        )

    submission = CoreDecisionSubmission(
        id=str(uuid4()),
        claim_id=claim_id,
        adjudication_run_id=adjudication.id,
        submission_digest=submission_digest,
        request_id=str(uuid4()),
        policy_number=request.policy_number,
        officer_decision=request.decision,
        officer_payable_amount=amount,
        officer_remarks=request.remarks,
        officer_confirmed_at=datetime.now(timezone.utc),
        status="pending",
    )
    db.add(submission)
    try:
        db.commit()
        db.refresh(submission)
    except IntegrityError as error:
        db.rollback()
        existing = db.scalar(
            select(CoreDecisionSubmission).where(
                CoreDecisionSubmission.claim_id == claim_id,
                CoreDecisionSubmission.adjudication_run_id == adjudication.id,
            )
        )
        if existing is None:
            raise HTTPException(
                status_code=500,
                detail="Could not persist the core submission",
            ) from error
        if existing.submission_digest == submission_digest:
            return _submission_response(db, existing)
        raise HTTPException(
            status_code=409,
            detail="This adjudication run already has an officer decision submission",
        ) from error

    background_tasks.add_task(
        process_core_submission,
        submission.id,
        settings.database_url,
        core_client,
    )
    return _submission_response(db, submission)


@router.get(
    "/api/claims/{claim_id}/core-submissions/latest",
    response_model=CoreSubmissionStatusResponse,
    summary="Get the latest officer decision and core-system submission status",
)
def get_latest_core_submission(
    claim_id: str,
    db: Session = Depends(get_db),
) -> CoreSubmissionStatusResponse:
    if db.get(Claim, claim_id) is None:
        raise HTTPException(status_code=404, detail="Claim not found")
    submission = db.scalar(
        select(CoreDecisionSubmission)
        .where(CoreDecisionSubmission.claim_id == claim_id)
        .order_by(
            desc(CoreDecisionSubmission.created_at),
            desc(CoreDecisionSubmission.id),
        )
        .limit(1)
    )
    if submission is None:
        return CoreSubmissionStatusResponse(
            claim_id=claim_id,
            status="not_submitted",
        )
    return _submission_response(db, submission)


def _queue_existing_submission(
    *,
    submission_id: str,
    allowed_statuses: tuple[str, ...],
    action: str,
    reconcile_before_retry: bool,
    background_tasks: BackgroundTasks,
    settings: Settings,
    db: Session,
    core_client: CoreSoapClient,
) -> CoreSubmissionStatusResponse:
    submission = db.get(CoreDecisionSubmission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="Core submission not found")
    current_status = submission.status
    if current_status not in allowed_statuses:
        raise HTTPException(
            status_code=409,
            detail=f"Core submission in {current_status} state is not eligible",
        )
    if current_status == "submission_failed" and not submission.retry_eligible:
        raise HTTPException(
            status_code=409,
            detail="This core failure is not eligible for automatic retry",
        )
    changed = db.execute(
        update(CoreDecisionSubmission)
        .where(
            CoreDecisionSubmission.id == submission_id,
            CoreDecisionSubmission.status == current_status,
        )
        .values(status="pending", sanitized_error=None)
        .execution_options(synchronize_session=False)
    )
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Core submission status changed; retrieve its latest state",
        )
    db.commit()
    db.expire(submission)
    db.refresh(submission)
    background_tasks.add_task(
        process_core_submission,
        submission.id,
        settings.database_url,
        core_client,
        action=action,
        reconcile_before_retry=reconcile_before_retry,
    )
    return _submission_response(db, submission)


@router.post(
    "/api/core-submissions/{submission_id}/retry",
    response_model=CoreSubmissionStatusResponse,
    status_code=202,
    summary="Retry an eligible decision using its original idempotency key",
)
def retry_core_submission(
    submission_id: str,
    background_tasks: BackgroundTasks,
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
    core_client: CoreSoapClient = Depends(_get_core_client),
) -> CoreSubmissionStatusResponse:
    submission = db.get(CoreDecisionSubmission, submission_id)
    if submission is None:
        raise HTTPException(status_code=404, detail="Core submission not found")
    was_uncertain = submission.status == "reconciliation_required"
    return _queue_existing_submission(
        submission_id=submission_id,
        allowed_statuses=("submission_failed", "reconciliation_required"),
        action="submit",
        reconcile_before_retry=was_uncertain,
        background_tasks=background_tasks,
        settings=settings,
        db=db,
        core_client=core_client,
    )


@router.post(
    "/api/core-submissions/{submission_id}/reconcile",
    response_model=CoreSubmissionStatusResponse,
    status_code=202,
    summary="Query core status after an uncertain submission outcome",
)
def reconcile_core_submission(
    submission_id: str,
    background_tasks: BackgroundTasks,
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
    core_client: CoreSoapClient = Depends(_get_core_client),
) -> CoreSubmissionStatusResponse:
    return _queue_existing_submission(
        submission_id=submission_id,
        allowed_statuses=("reconciliation_required",),
        action="reconcile",
        reconcile_before_retry=False,
        background_tasks=background_tasks,
        settings=settings,
        db=db,
        core_client=core_client,
    )

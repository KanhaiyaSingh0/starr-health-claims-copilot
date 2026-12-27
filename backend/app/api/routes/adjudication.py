"""Policy-cited claim adjudication and gated evaluation hook APIs."""

import logging
import hmac
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from urllib.parse import quote, urlencode
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from backend.app.core.config import Settings, get_app_settings
from backend.app.core.auth import authorize_officer_request, require_officer
from backend.app.db.models import (
    AdjudicationRun,
    ApplicationUser,
    Claim,
    Document,
    EvaluationSubmission,
    PolicyReasoningRecord,
)
from backend.app.db.session import get_db
from backend.app.modules.document_ingestion.capacity import (
    ProcessingSlot,
    reserve_processing_slot,
)
from backend.app.modules.adjudication.engine import adjudicate
from backend.app.modules.adjudication.models import AdjudicationResult
from backend.app.modules.adjudication.schemas import (
    AdjudicationRequest,
    AdjudicationResultResponse,
    AdjudicationRunResponse,
    ChallengeEvaluationAccepted,
    ChallengeEvaluationRequest,
    ChallengeEvaluationStatus,
    EvaluationRunResponse,
)
from backend.app.modules.policy.reasoning import reason_about_policy
from backend.app.modules.policy.schemas import PolicyFactEvidence, PolicyReasoningResponse
from backend.app.modules.evaluation_hook.processing import (
    _initial_result,
    process_evaluation_submission,
)
from backend.app.modules.evaluation_hook.remote_files import (
    RemoteFileError,
    validate_remote_url,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["adjudication"])


def _result_response(result: AdjudicationResult) -> AdjudicationResultResponse:
    return AdjudicationResultResponse(
        claim_type=result.claim_type.value,
        policy_version=result.policy_version.value if result.policy_version else None,
        policy_plan=result.policy_plan,
        gross_amount=result.gross_amount,
        calculations=[
            {
                "original_amount": item.original_amount,
                "deduction_amount": item.deduction_amount,
                "remaining_amount": item.remaining_amount,
                "applied_rule": item.applied_rule,
                "policy_clause_ref": item.policy_clause_ref,
                "explanation": item.explanation,
            }
            for item in result.calculations
        ],
        amount_after_deductions=result.amount_after_deductions,
        age_copay_percent=result.age_copay_percent,
        network_copay_percent=result.network_copay_percent,
        applied_copay_percent=result.applied_copay_percent,
        copay_amount=result.copay_amount,
        payable_amount=result.payable_amount,
        decision=result.decision.value,
        reason=result.reason,
        review_reasons=list(result.review_reasons),
        clause_references=[
            {
                "reference_id": reference.reference_id,
                "policy_name": reference.policy_name,
                "clause": reference.clause,
                "source_page": reference.source_page,
                "source": reference.source,
            }
            for reference in result.clause_references
        ],
    )


def _challenge_status_key(request: Request, submission: EvaluationSubmission) -> str:
    settings: Settings = request.app.state.settings
    signing_key = (
        settings.auth_signing_key.get_secret_value()
        if (
            settings.auth_signing_key is not None
            and settings.auth_signing_key.get_secret_value()
        )
        else request.app.state.auth_signing_key
    )
    payload = f"evaluation-status:{submission.id}:{submission.request_digest}".encode()
    return hmac.new(signing_key.encode(), payload, "sha256").hexdigest()


def _challenge_status_url(
    request: Request,
    submission: EvaluationSubmission,
) -> str:
    claim_id = quote(submission.claim_id, safe="")
    query = urlencode({"status_key": _challenge_status_key(request, submission)})
    return f"/api/eval/claims/{claim_id}?{query}"


def _unique_extraction(claim: Claim, field_name: str) -> str | None:
    values: set[str] = set()
    for document in claim.documents:
        for extraction in document.extractions:
            if extraction.field_name == field_name and extraction.value is not None:
                values.add(str(extraction.value))
    return next(iter(values)) if len(values) == 1 else None


def _parse_extracted_date(claim: Claim, field_name: str) -> date | None:
    value = _unique_extraction(claim, field_name)
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        logger.warning(
            "invalid_extracted_claim_date",
            extra={"claim_id": claim.id, "field_name": field_name},
        )
        return None


def _parse_extracted_decimal(claim: Claim, field_name: str) -> Decimal | None:
    value = _unique_extraction(claim, field_name)
    if value is None:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        logger.warning(
            "invalid_extracted_claim_amount",
            extra={"claim_id": claim.id, "field_name": field_name},
        )
        return None


def _merge_claim_sources(request: AdjudicationRequest, claim: Claim) -> AdjudicationRequest:
    discharge_text = request.discharge_summary_text
    if discharge_text is None:
        summary_pages = [
            page.text
            for document in claim.documents
            if document.classification == "discharge"
            for page in document.pages
        ]
        discharge_text = "\n".join(summary_pages) or None

    updates: dict[str, object] = {"discharge_summary_text": discharge_text}
    for field_name in ("admission_date", "discharge_date"):
        if getattr(request, field_name) is None:
            updates[field_name] = _parse_extracted_date(claim, field_name)
    if request.diagnosis is None:
        updates["diagnosis"] = _unique_extraction(claim, "diagnosis")
    if request.gross_amount is None:
        updates["gross_amount"] = _parse_extracted_decimal(claim, "total_billed")
    return request.model_copy(update=updates)


def _store_run(
    db: Session,
    *,
    claim_id: str | None,
    endpoint: str,
    input_snapshot: dict[str, object],
    result: AdjudicationResult,
    policy_reasoning: PolicyReasoningResponse | None = None,
) -> AdjudicationRunResponse:
    run = AdjudicationRun(
        id=str(uuid4()),
        claim_id=claim_id,
        endpoint=endpoint,
        input_snapshot=input_snapshot,
        result=_result_response(result).model_dump(mode="json"),
    )
    try:
        db.add(run)
        db.flush()
        if policy_reasoning is not None:
            db.add(
                PolicyReasoningRecord(
                    adjudication_run_id=run.id,
                    result=policy_reasoning.model_dump(mode="json"),
                )
            )
        db.commit()
        db.refresh(run)
    except Exception as error:
        db.rollback()
        logger.error(
            "adjudication_audit_persistence_failed",
            extra={
                "claim_id": claim_id,
                "endpoint": endpoint,
                "error_type": type(error).__name__,
            },
        )
        raise HTTPException(
            status_code=500,
            detail="Could not persist adjudication audit record",
        ) from error
    return AdjudicationRunResponse(
        run_id=run.id,
        status_url=(
            f"/api/eval/claims/{run.id}"
            if endpoint == "evaluation_api"
            else f"/api/adjudications/{run.id}"
        ),
        created_at=run.created_at,
        result=_result_response(result),
        policy_reasoning=policy_reasoning,
    )


def _policy_facts(
    request: AdjudicationRequest,
    claim: Claim | None,
) -> list[PolicyFactEvidence]:
    facts: list[PolicyFactEvidence] = []
    for field_name, value in request.model_dump(mode="json").items():
        if value is None or value == [] or field_name == "policy_question":
            continue
        facts.append(
            PolicyFactEvidence(
                fact_id=f"request:{field_name}",
                field_name=field_name,
                value=value,
                method="officer_supplied",
            )
        )
    if claim is not None:
        for document in claim.documents:
            for extraction in document.extractions:
                if extraction.value is None:
                    continue
                facts.append(
                    PolicyFactEvidence(
                        fact_id=(
                            f"document:{document.id}:{extraction.field_name}:"
                            f"{extraction.source_page}"
                        ),
                        field_name=extraction.field_name,
                        value=extraction.value,
                        source_document_id=document.id,
                        source_page=extraction.source_page,
                        confidence=extraction.confidence,
                        method=extraction.method,
                    )
                )
    return facts


def _reason_about_request(
    db: Session,
    settings: Settings,
    request: AdjudicationRequest,
    result: AdjudicationResult,
    claim: Claim | None,
) -> PolicyReasoningResponse:
    return reason_about_policy(
        db,
        settings,
        policy_plan=request.policy_plan,
        policy_identifier=request.policy_identifier,
        facts=_policy_facts(request, claim),
        result=result,
        question=request.policy_question,
        diagnosis=request.diagnosis,
    )


def _queue_evaluation_submission(
    request_context: Request,
    background_tasks: BackgroundTasks,
    request: ChallengeEvaluationRequest,
    settings: Settings,
    db: Session,
    snapshot: dict[str, object],
    digest: str,
    reservation: ProcessingSlot,
) -> ChallengeEvaluationAccepted:
    submission = EvaluationSubmission(
        id=str(uuid4()),
        claim_id=request.claim_id,
        policy_number=request.policy_number,
        request_digest=digest,
        input_snapshot=snapshot,
        status="queued",
        result=_initial_result(request.network),
        ingestion_claim_id=str(uuid4()),
    )
    db.add(submission)
    try:
        db.commit()
        db.refresh(submission)
    except IntegrityError as error:
        db.rollback()
        existing = db.scalar(
            select(EvaluationSubmission).where(
                EvaluationSubmission.claim_id == request.claim_id
            )
        )
        if existing is None:
            raise HTTPException(
                status_code=500,
                detail="Could not persist evaluation submission",
            ) from error
        if existing.request_digest != digest:
            raise HTTPException(
                status_code=409,
                detail="This challenge claim_id already has a different evaluation request",
            ) from error
        return ChallengeEvaluationAccepted(
            run_id=existing.id,
            status_url=_challenge_status_url(request_context, existing),
            created_at=existing.created_at,
            status=existing.status,
        )

    reservation.schedule(
        background_tasks,
        process_evaluation_submission,
        submission.id,
        settings,
    )
    return ChallengeEvaluationAccepted(
        run_id=submission.id,
        status_url=_challenge_status_url(request_context, submission),
        created_at=submission.created_at,
        status="queued",
    )


@router.post(
    "/api/claims/{claim_id}/adjudicate",
    response_model=AdjudicationRunResponse,
    summary="Adjudicate a processed claim with supplied core and bill facts",
)
def adjudicate_claim(
    claim_id: str,
    request: AdjudicationRequest,
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
    _officer: ApplicationUser = Depends(require_officer),
) -> AdjudicationRunResponse:
    claim = db.scalar(
        select(Claim)
        .where(Claim.id == claim_id)
        .options(
            selectinload(Claim.documents).selectinload(Document.extractions),
            selectinload(Claim.documents).selectinload(Document.pages),
        )
    )
    if claim is None:
        raise HTTPException(status_code=404, detail="Claim not found")
    resolved_request = _merge_claim_sources(request, claim)
    result = adjudicate(resolved_request.to_engine_input())
    policy_reasoning = _reason_about_request(
        db, settings, resolved_request, result, claim
    )
    return _store_run(
        db,
        claim_id=claim_id,
        endpoint="claim_adjudication",
        input_snapshot=resolved_request.model_dump(mode="json"),
        result=result,
        policy_reasoning=policy_reasoning,
    )


@router.post(
    "/api/eval/claims",
    response_model=ChallengeEvaluationAccepted | AdjudicationRunResponse,
    summary="Run the public challenge evaluation hook or a structured evaluation",
)
def evaluate_claim(
    request_context: Request,
    background_tasks: BackgroundTasks,
    request: ChallengeEvaluationRequest | AdjudicationRequest,
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> ChallengeEvaluationAccepted | AdjudicationRunResponse:
    if not settings.evaluation_api_enabled:
        raise HTTPException(status_code=404, detail="Evaluation API is disabled")
    if isinstance(request, ChallengeEvaluationRequest):
        if len(request.files) > settings.max_upload_files:
            raise HTTPException(
                status_code=413,
                detail=f"A claim may contain at most {settings.max_upload_files} files",
            )
        snapshot = request.model_dump(mode="json")
        digest = sha256(
            json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

        existing = db.scalar(
            select(EvaluationSubmission).where(
                EvaluationSubmission.claim_id == request.claim_id
            )
        )
        if existing is not None:
            if existing.request_digest != digest:
                raise HTTPException(
                    status_code=409,
                    detail="This challenge claim_id already has a different evaluation request",
                )
            return ChallengeEvaluationAccepted(
                run_id=existing.id,
                status_url=_challenge_status_url(request_context, existing),
                created_at=existing.created_at,
                status=existing.status,
            )

        try:
            for url in request.files:
                validate_remote_url(str(url))
        except RemoteFileError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

        reservation = reserve_processing_slot()
        if reservation is None:
            raise HTTPException(
                status_code=503,
                detail="Document processing capacity is busy; retry shortly",
            )
        try:
            return _queue_evaluation_submission(
                request_context,
                background_tasks,
                request,
                settings,
                db,
                snapshot,
                digest,
                reservation,
            )
        finally:
            reservation.release()

    authorize_officer_request(request_context, db)
    result = adjudicate(request.to_engine_input())
    policy_reasoning = _reason_about_request(db, settings, request, result, None)
    return _store_run(
        db,
        claim_id=None,
        endpoint="evaluation_api",
        input_snapshot=request.model_dump(mode="json"),
        result=result,
        policy_reasoning=policy_reasoning,
    )


@router.get(
    "/api/adjudications/{run_id}",
    response_model=EvaluationRunResponse,
    summary="Retrieve a claim adjudication audit record",
)
def get_adjudication_run(
    run_id: str,
    db: Session = Depends(get_db),
    _officer: ApplicationUser = Depends(require_officer),
) -> EvaluationRunResponse:
    run = db.get(AdjudicationRun, run_id)
    if run is None or run.endpoint != "claim_adjudication":
        raise HTTPException(status_code=404, detail="Adjudication run not found")
    return EvaluationRunResponse(
        run_id=run.id,
        status_url=f"/api/adjudications/{run.id}",
        created_at=run.created_at,
        result=AdjudicationResultResponse.model_validate(run.result),
        input_snapshot=run.input_snapshot,
        policy_reasoning=_stored_policy_reasoning(db, run.id),
    )


def _stored_policy_reasoning(
    db: Session,
    run_id: str,
) -> PolicyReasoningResponse | None:
    record = db.scalar(
        select(PolicyReasoningRecord).where(
            PolicyReasoningRecord.adjudication_run_id == run_id
        )
    )
    return (
        PolicyReasoningResponse.model_validate(record.result)
        if record is not None
        else None
    )


@router.get(
    "/api/eval/claims/{run_id}",
    response_model=ChallengeEvaluationStatus | EvaluationRunResponse,
    summary="Retrieve challenge processing status or a structured evaluation result",
)
def get_evaluation_run(
    run_id: str,
    request: Request,
    status_key: str | None = None,
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> ChallengeEvaluationStatus | EvaluationRunResponse:
    if not settings.evaluation_api_enabled:
        raise HTTPException(status_code=404, detail="Evaluation API is disabled")
    submission = db.scalar(
        select(EvaluationSubmission).where(EvaluationSubmission.claim_id == run_id)
    )
    if submission is not None:
        expected_key = _challenge_status_key(request, submission)
        if status_key is None or not hmac.compare_digest(
            status_key.encode("utf-8"),
            expected_key.encode("utf-8"),
        ):
            raise HTTPException(status_code=404, detail="Evaluation status not found")
        status_url = _challenge_status_url(request, submission)
        return ChallengeEvaluationStatus(
            run_id=submission.id,
            status_url=status_url,
            created_at=submission.created_at,
            input_snapshot=submission.input_snapshot,
            status=submission.status,
            result=submission.result,
            error_message=submission.error_message,
        )
    authorize_officer_request(request, db)
    run = db.get(AdjudicationRun, run_id)
    if run is None or run.endpoint != "evaluation_api":
        raise HTTPException(status_code=404, detail="Evaluation run not found")
    return EvaluationRunResponse(
        run_id=run.id,
        status_url=f"/api/eval/claims/{run.id}",
        created_at=run.created_at,
        status="ready",
        result=AdjudicationResultResponse.model_validate(run.result),
        input_snapshot=run.input_snapshot,
        policy_reasoning=_stored_policy_reasoning(db, run.id),
    )

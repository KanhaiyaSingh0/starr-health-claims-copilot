"""Queued document processing and result assembly for the challenge hook."""

import asyncio
import hashlib
import io
import json
import logging
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.core.config import Settings
from backend.app.db.models import (
    Claim,
    Document,
    EvaluationSubmission,
    ProcessingJob,
)
from backend.app.db.session import get_session_factory
from backend.app.modules.adjudication.engine import adjudicate, classify_claim_type
from backend.app.modules.adjudication.models import AdjudicationInput
from backend.app.modules.adjudication.schemas import (
    AdjudicationRequest,
    AdjudicationResultResponse,
)
from backend.app.modules.document_ingestion.processing import process_job
from backend.app.modules.document_ingestion.storage import (
    StagedDocument,
    inspect_claim_persistence,
    remove_staged_documents,
    store_upload,
)
from backend.app.modules.evaluation_hook.remote_files import download_remote_file

logger = logging.getLogger(__name__)
_FIELDS = (
    "patient_name",
    "admission_date",
    "discharge_date",
    "diagnosis",
    "total_billed",
)


def _public_value(value: object | None) -> str | int | float | None:
    if value is None or isinstance(value, (str, int, float)):
        return value
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return str(value)
    return int(amount) if amount == amount.to_integral_value() else float(amount)


def _challenge_result_payload(
    engine_result,
    fields: dict[str, object | None],
) -> dict[str, object]:
    result = AdjudicationResultResponse(
        claim_type=engine_result.claim_type.value,
        policy_version=(
            engine_result.policy_version.value
            if engine_result.policy_version
            else None
        ),
        policy_plan=engine_result.policy_plan,
        gross_amount=engine_result.gross_amount,
        calculations=[
            {
                "original_amount": item.original_amount,
                "deduction_amount": item.deduction_amount,
                "remaining_amount": item.remaining_amount,
                "applied_rule": item.applied_rule,
                "policy_clause_ref": item.policy_clause_ref,
                "explanation": item.explanation,
            }
            for item in engine_result.calculations
        ],
        amount_after_deductions=engine_result.amount_after_deductions,
        age_copay_percent=engine_result.age_copay_percent,
        network_copay_percent=engine_result.network_copay_percent,
        applied_copay_percent=engine_result.applied_copay_percent,
        copay_amount=engine_result.copay_amount,
        payable_amount=engine_result.payable_amount,
        decision=engine_result.decision.value,
        reason=engine_result.reason,
        review_reasons=list(engine_result.review_reasons),
        clause_references=[
            {
                "reference_id": reference.reference_id,
                "policy_name": reference.policy_name,
                "clause": reference.clause,
                "source_page": reference.source_page,
                "source": reference.source,
            }
            for reference in engine_result.clause_references
        ],
    ).model_dump(mode="json")
    result["payable_amount"] = (
        _public_value(engine_result.payable_amount)
        if engine_result.payable_amount is not None
        else 0
    )
    result["fields"] = {name: _public_value(fields.get(name)) for name in _FIELDS}
    result["fraud_flags"] = []
    return result


def _initial_result(network: bool) -> dict[str, object]:
    result = adjudicate(
        AdjudicationRequest(network_status=network).to_engine_input()
    )
    return _challenge_result_payload(result, {})


def _stored_field_values(claim: Claim) -> dict[str, object | None]:
    values: dict[str, object | None] = {}
    for name in _FIELDS:
        found = {
            str(extraction.value)
            for document in claim.documents
            for extraction in document.extractions
            if extraction.field_name == name and extraction.value is not None
        }
        values[name] = next(iter(found)) if len(found) == 1 else None
    if values["total_billed"] is not None:
        try:
            values["total_billed"] = Decimal(str(values["total_billed"]))
        except InvalidOperation:
            values["total_billed"] = None
    return values


def _engine_input(
    claim: Claim,
    values: dict[str, object | None],
    network: bool,
) -> AdjudicationInput:
    from datetime import date

    def parsed_date(name: str):
        value = values[name]
        if not isinstance(value, str):
            return None
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None

    summary = "\n".join(
        page.text
        for document in claim.documents
        if document.classification == "discharge"
        for page in document.pages
    )
    return AdjudicationRequest(
        admission_date=parsed_date("admission_date"),
        discharge_date=parsed_date("discharge_date"),
        discharge_summary_text=summary or None,
        diagnosis=(
            str(values["diagnosis"])
            if values["diagnosis"] is not None
            else None
        ),
        gross_amount=(
            values["total_billed"]
            if isinstance(values["total_billed"], Decimal)
            else None
        ),
        network_status=network,
    ).to_engine_input()


def _stage_remote_file(
    content: bytes,
    filename: str,
    claim_id: str,
    settings: Settings,
) -> StagedDocument:
    upload = UploadFile(file=io.BytesIO(content), filename=filename)
    return asyncio.run(store_upload(upload, claim_id, settings))


def process_evaluation_submission(
    submission_id: str,
    settings: Settings,
) -> None:
    """Download, ingest, classify, extract, adjudicate, and persist one hook job."""
    factory = get_session_factory(settings.database_url)
    staged: list[StagedDocument] = []
    documents_persisted = False
    job_id = ""
    with factory() as session:
        submission = session.get(EvaluationSubmission, submission_id)
        if submission is None or submission.status != "queued":
            return
        submission.status = "processing"
        session.commit()
        snapshot = dict(submission.input_snapshot)
        ingestion_claim_id = submission.ingestion_claim_id

    try:
        urls = snapshot["files"]
        if not isinstance(urls, list):
            raise ValueError("Evaluation submission has no valid file list")
        total_bytes = 0
        digests: set[str] = set()
        for url in urls:
            remote = download_remote_file(
                str(url),
                max_bytes=settings.max_upload_bytes,
                timeout_seconds=settings.evaluation_download_timeout_seconds,
            )
            total_bytes += len(remote.content)
            if total_bytes > settings.max_total_upload_bytes:
                raise ValueError("Combined remote files exceed the configured size limit")
            document = _stage_remote_file(
                remote.content,
                remote.filename,
                ingestion_claim_id,
                settings,
            )
            if document.sha256 in digests:
                remove_staged_documents([document], settings)
                raise ValueError("Evaluation request contains duplicate file content")
            digests.add(document.sha256)
            staged.append(document)
            del remote

        job_id = str(uuid4())
        claim = Claim(id=ingestion_claim_id, status="queued")
        job = ProcessingJob(
            id=job_id,
            claim_id=ingestion_claim_id,
            status="queued",
            total_documents=len(staged),
        )
        for item in staged:
            claim.documents.append(
                Document(
                    id=item.document_id,
                    claim_id=ingestion_claim_id,
                    original_filename=item.original_filename,
                    content_type=item.content_type,
                    file_size=item.file_size,
                    sha256=item.sha256,
                    storage_path=item.storage_path,
                    status="queued",
                )
            )
        with factory() as session:
            session.add(claim)
            session.add(job)
            try:
                session.commit()
            except Exception:
                session.rollback()
                persistence = inspect_claim_persistence(
                    session,
                    ingestion_claim_id,
                    job_id,
                    staged,
                )
                if persistence != "committed":
                    raise
                logger.warning(
                    "evaluation_persistence_commit_acknowledgement_lost",
                    extra={"submission_id": submission_id},
                )
        documents_persisted = True

        process_job(job_id, settings)
        with factory() as session:
            claim = session.scalar(
                select(Claim)
                .where(Claim.id == ingestion_claim_id)
                .options(
                    selectinload(Claim.documents).selectinload(Document.extractions),
                    selectinload(Claim.documents).selectinload(Document.pages),
                    selectinload(Claim.fraud_findings),
                )
            )
            job = session.get(ProcessingJob, job_id)
            submission = session.get(EvaluationSubmission, submission_id)
            if claim is None or job is None or submission is None:
                raise RuntimeError("Evaluation processing records were not persisted")

            values = _stored_field_values(claim)
            engine_input = _engine_input(
                claim,
                values,
                network=bool(snapshot["network"]),
            )
            result = adjudicate(engine_input)
            payload = _challenge_result_payload(result, values)
            payload["fraud_flags"] = sorted(
                {finding.fraud_flag for finding in claim.fraud_findings}
            )
            submission.result = payload
            submission.status = "ready" if job.status == "ready" else "failed"
            submission.error_message = job.error_message
            session.commit()
    except Exception as error:
        if not documents_persisted:
            try:
                with factory() as verification_session:
                    persistence = inspect_claim_persistence(
                        verification_session,
                        ingestion_claim_id,
                        job_id,
                        staged,
                    )
            except Exception as verification_error:
                persistence = "incomplete"
                logger.error(
                    "evaluation_persistence_outcome_unknown",
                    extra={
                        "submission_id": submission_id,
                        "error_type": type(verification_error).__name__,
                    },
                )
            if persistence == "absent":
                remove_staged_documents(staged, settings)
            else:
                logger.error(
                    "evaluation_persistence_outcome_incomplete_objects_preserved",
                    extra={"submission_id": submission_id},
                )
        logger.error(
            "challenge_evaluation_processing_failed",
            extra={"submission_id": submission_id, "error_type": type(error).__name__},
        )
        with factory() as session:
            submission = session.get(EvaluationSubmission, submission_id)
            if submission is not None:
                submission.status = "failed"
                submission.error_message = f"{type(error).__name__}: evaluation failed"
                session.commit()

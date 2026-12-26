"""Persisted officer decision submission and uncertain-outcome reconciliation."""

import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import CoreDecisionSubmission
from backend.app.db.session import get_session_factory
from backend.app.modules.core_system.soap_client import (
    CoreSoapClient,
    CoreSoapError,
    SoapFaultError,
    SoapProtocolError,
    SoapTimeoutError,
    SoapTransportError,
)

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def recover_interrupted_submissions(session: Session) -> int:
    """Mark persisted in-flight decisions uncertain after an application restart."""
    submissions = session.scalars(
        select(CoreDecisionSubmission).where(
            CoreDecisionSubmission.status == "pending"
        )
    )
    recovered = 0
    for submission in submissions:
        submission.status = "reconciliation_required"
        submission.reconciled_at = _utc_now()
        submission.sanitized_error = (
            "Processing stopped while the server was unavailable; reconcile core "
            "status before retrying."
        )
        submission.core_response = {"reconciliation": "application_restart"}
        logger.warning(
            "core_submission_interrupted_by_restart",
            extra={
                "correlation_id": submission.request_id,
                "operation": "SubmitClaimDecision",
                "outcome": "reconciliation_required",
            },
        )
        recovered += 1
    if recovered:
        session.commit()
    return recovered


def _soap_amount(value: Decimal | None) -> str | None:
    return format(value, ".2f") if value is not None else None


def _record_reconciliation(
    session: Session,
    submission: CoreDecisionSubmission,
    client: CoreSoapClient,
) -> None:
    submission.attempt_count += 1
    submission.last_attempt_at = _utc_now()
    try:
        core_status = client.get_claim_status(submission.claim_id)
    except CoreSoapError as error:
        submission.status = "reconciliation_required"
        submission.reconciled_at = _utc_now()
        submission.sanitized_error = (
            "Core status could not be confirmed; officer reconciliation is required."
        )
        submission.core_response = {
            "reconciliation": "unavailable",
            "error_type": type(error).__name__,
        }
        logger.warning(
            "core_submission_reconciliation_unavailable",
            extra={
                "correlation_id": submission.request_id,
                "operation": "GetClaimStatus",
                "outcome": "unavailable",
            },
        )
    else:
        submission.status = "reconciliation_required"
        submission.reconciled_at = _utc_now()
        submission.core_reference_number = core_status.reference_number
        submission.core_status = core_status.status
        submission.core_response = {
            "Status": core_status.status,
            "ReferenceNumber": core_status.reference_number,
            "PayableAmount": _soap_amount(core_status.payable_amount),
        }
        submission.sanitized_error = (
            "Core status was queried, but the response cannot be tied to this "
            "RequestId. Review the core response before retrying."
        )
        logger.info(
            "core_submission_reconciled",
            extra={
                "correlation_id": submission.request_id,
                "operation": "GetClaimStatus",
                "outcome": "requires_officer_review",
            },
        )
    session.commit()


def _mark_failed(
    session: Session,
    submission: CoreDecisionSubmission,
    message: str,
    error_type: str,
    *,
    retry_eligible: bool = False,
) -> None:
    submission.status = "submission_failed"
    submission.retry_eligible = retry_eligible
    submission.sanitized_error = message
    submission.core_response = {"error_type": error_type}
    session.commit()
    logger.warning(
        "core_decision_submission_failed",
        extra={
            "correlation_id": submission.request_id,
            "operation": "SubmitClaimDecision",
            "outcome": "failed",
            "error_type": error_type,
        },
    )


def process_core_submission(
    submission_id: str,
    database_url: str,
    client: CoreSoapClient,
    *,
    action: Literal["submit", "reconcile"] = "submit",
    reconcile_before_retry: bool = False,
) -> None:
    """Process an outbox record without logging claim details or SOAP payloads."""
    factory = get_session_factory(database_url)
    with factory() as session:
        submission = session.get(CoreDecisionSubmission, submission_id)
        if submission is None or submission.status != "pending":
            return

        if action == "reconcile":
            _record_reconciliation(session, submission, client)
            return

        if reconcile_before_retry:
            _record_reconciliation(session, submission, client)
            submission.status = "pending"
            submission.sanitized_error = None
            session.commit()

        submission.attempt_count += 1
        submission.last_attempt_at = _utc_now()
        session.commit()
        try:
            acknowledgement = client.submit_claim_decision(
                claim_id=submission.claim_id,
                decision=submission.officer_decision,
                payable_amount=submission.officer_payable_amount,
                remarks=submission.officer_remarks or "",
                request_id=submission.request_id,
            )
        except (SoapTimeoutError, SoapTransportError, SoapProtocolError) as error:
            logger.warning(
                "core_submission_outcome_uncertain",
                extra={
                    "correlation_id": submission.request_id,
                    "operation": "SubmitClaimDecision",
                    "outcome": "reconciliation_required",
                    "error_type": type(error).__name__,
                },
            )
            _record_reconciliation(session, submission, client)
            return
        except SoapFaultError as error:
            _mark_failed(
                session,
                submission,
                error.safe_message,
                f"soap_fault:{error.code}",
                retry_eligible=error.code in {"SYSTEM_BUSY", "SESSION_EXPIRED"},
            )
            return
        except CoreSoapError as error:
            _mark_failed(
                session,
                submission,
                "Core submission could not be configured or completed.",
                type(error).__name__,
                retry_eligible=True,
            )
            return

        submission.status = "submitted_successfully"
        submission.retry_eligible = False
        submission.submitted_at = _utc_now()
        submission.core_reference_number = acknowledgement.reference_number
        submission.core_status = acknowledgement.status
        submission.core_response = {
            "ReferenceNumber": acknowledgement.reference_number,
            "Status": acknowledgement.status,
        }
        submission.sanitized_error = None
        session.commit()
        logger.info(
            "core_decision_submitted",
            extra={
                "correlation_id": submission.request_id,
                "operation": "SubmitClaimDecision",
                "outcome": "submitted_successfully",
            },
        )

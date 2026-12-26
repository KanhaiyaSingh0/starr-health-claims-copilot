"""Officer-approved core-submission request and status contracts."""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

OfficerDecision = Literal["approve", "partial", "reject", "query"]
CoreSubmissionState = Literal[
    "not_submitted",
    "pending",
    "submitted_successfully",
    "submission_failed",
    "reconciliation_required",
]


class OfficerDecisionSubmissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adjudication_run_id: str = Field(min_length=1, max_length=36)
    decision: OfficerDecision
    payable_amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    officer_confirmed: Literal[True]
    policy_number: str | None = Field(default=None, max_length=255)
    remarks: str | None = Field(default=None, max_length=2000)


class CoreSubmissionStatusResponse(BaseModel):
    claim_id: str
    status: CoreSubmissionState
    submission_id: str | None = None
    adjudication_run_id: str | None = None
    ai_recommendation: dict[str, Any] | None = None
    policy_number: str | None = None
    officer_decision: OfficerDecision | None = None
    officer_payable_amount: Decimal | None = None
    officer_remarks: str | None = None
    officer_confirmed_at: datetime | None = None
    request_id: str | None = None
    attempt_count: int = 0
    retry_eligible: bool = False
    last_attempt_at: datetime | None = None
    submitted_at: datetime | None = None
    reconciled_at: datetime | None = None
    core_reference_number: str | None = None
    core_status: str | None = None
    core_response: dict[str, Any] | None = None
    sanitized_error: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

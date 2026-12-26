"""Validated API contracts for adjudication requests and audit results."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from backend.app.modules.adjudication.models import (
    AdjudicationInput,
    BillLineItem,
    LineCategory,
    Plan,
    RoomType,
)
from backend.app.modules.policy.schemas import PolicyReasoningResponse


class BillLineItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=1, max_length=300)
    category: LineCategory
    amount: Decimal = Field(ge=0)
    cataract_related: bool | None = None


class AdjudicationRequest(BaseModel):
    """Caller/core-provided facts; omitted required facts produce a query."""

    model_config = ConfigDict(extra="forbid")

    policy_plan: Plan | None = None
    policy_identifier: str | None = Field(default=None, min_length=1, max_length=255)
    policy_question: str | None = Field(default=None, max_length=1000)
    admission_date: date | None = None
    discharge_date: date | None = None
    discharge_summary_text: str | None = None
    diagnosis: str | None = None
    line_items: list[BillLineItemRequest] = Field(default_factory=list)
    gross_amount: Decimal | None = Field(default=None, ge=0)
    policy_start_date: date | None = None
    continuous_coverage: bool | None = None
    continuous_coverage_start_date: date | None = None
    illness_onset_date: date | None = None
    is_accident: bool | None = None
    age_at_admission: int | None = Field(default=None, ge=0, le=125)
    sum_insured: Decimal | None = Field(default=None, ge=0)
    available_sum_insured: Decimal | None = Field(default=None, ge=0)
    room_type: RoomType | None = None
    room_days: int | None = Field(default=None, ge=1)
    cataract_eye_count: int | None = Field(default=None, ge=1, le=2)
    daycare_procedure_covered: bool | None = None
    network_status: bool | None = None
    cosmetic_treatment: bool | None = None
    self_inflicted_injury: bool | None = None
    treatment_outside_india: bool | None = None
    documents_consistent: bool | None = None

    def to_engine_input(self) -> AdjudicationInput:
        return AdjudicationInput(
            policy_plan=self.policy_plan,
            admission_date=self.admission_date,
            discharge_date=self.discharge_date,
            discharge_summary_text=self.discharge_summary_text,
            diagnosis=self.diagnosis,
            line_items=tuple(
                BillLineItem(
                    description=item.description,
                    category=item.category,
                    amount=item.amount,
                    cataract_related=item.cataract_related,
                )
                for item in self.line_items
            ),
            gross_amount=self.gross_amount,
            policy_start_date=self.policy_start_date,
            continuous_coverage=self.continuous_coverage,
            continuous_coverage_start_date=self.continuous_coverage_start_date,
            illness_onset_date=self.illness_onset_date,
            is_accident=self.is_accident,
            age_at_admission=self.age_at_admission,
            sum_insured=self.sum_insured,
            available_sum_insured=self.available_sum_insured,
            room_type=self.room_type,
            room_days=self.room_days,
            cataract_eye_count=self.cataract_eye_count,
            daycare_procedure_covered=self.daycare_procedure_covered,
            network_status=self.network_status,
            cosmetic_treatment=self.cosmetic_treatment,
            self_inflicted_injury=self.self_inflicted_injury,
            treatment_outside_india=self.treatment_outside_india,
            documents_consistent=self.documents_consistent,
        )


class CalculationResponse(BaseModel):
    original_amount: Decimal
    deduction_amount: Decimal
    remaining_amount: Decimal
    applied_rule: str
    policy_clause_ref: str
    explanation: str


class PolicyReferenceResponse(BaseModel):
    reference_id: str
    policy_name: str
    clause: str
    source_page: int | None
    source: str


class AdjudicationResultResponse(BaseModel):
    claim_type: Literal["inpatient", "daycare", "unknown"]
    policy_version: Literal["pre_2027", "2027"] | None
    policy_plan: Plan | None
    gross_amount: Decimal | None
    calculations: list[CalculationResponse]
    amount_after_deductions: Decimal | None
    age_copay_percent: Decimal | None
    network_copay_percent: Decimal | None
    applied_copay_percent: Decimal | None
    copay_amount: Decimal | None
    payable_amount: Decimal | None
    decision: Literal["approve", "partial", "reject", "query"]
    reason: str
    review_reasons: list[str]
    clause_references: list[PolicyReferenceResponse]
    fields: dict[str, Any | None] = Field(
        default_factory=lambda: {
            "patient_name": None,
            "admission_date": None,
            "discharge_date": None,
            "diagnosis": None,
            "total_billed": None,
        }
    )
    fraud_flags: list[str] = Field(default_factory=list)


class AdjudicationRunResponse(BaseModel):
    run_id: str
    status_url: str
    created_at: datetime
    result: AdjudicationResultResponse
    policy_reasoning: PolicyReasoningResponse | None = None


class EvaluationRunResponse(AdjudicationRunResponse):
    status: Literal["ready"] = "ready"
    input_snapshot: dict[str, Any]


class ChallengeEvaluationRequest(BaseModel):
    """The public challenge hook's exact remote-document request."""

    model_config = ConfigDict(extra="forbid")

    claim_id: str = Field(
        min_length=1,
        max_length=100,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$",
    )
    policy_number: str = Field(min_length=1, max_length=255)
    files: list[HttpUrl] = Field(min_length=1)
    network: bool


class ChallengeEvaluationAccepted(BaseModel):
    run_id: str
    status_url: str
    created_at: datetime
    status: Literal["queued", "processing", "ready", "failed"]


class ChallengeEvaluationStatus(BaseModel):
    run_id: str
    status_url: str
    created_at: datetime
    input_snapshot: dict[str, Any]
    status: Literal["queued", "processing", "ready", "failed"]
    result: dict[str, Any]
    error_message: str | None = None

"""Request and response schemas for claim ingestion APIs."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ClaimStatus = Literal["queued", "processing", "ready", "failed"]
DocumentStatus = Literal["queued", "processing", "ready", "failed"]
JobStatus = Literal["queued", "processing", "ready", "failed"]


class ExtractedField(BaseModel):
    field_name: str | None = None
    value: Any | None = None
    source_document_id: str | None = None
    source_page: int | None = None
    confidence: float | None = None
    method: str | None = None


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    document_id: str
    claim_id: str
    original_filename: str
    content_type: str
    file_size: int
    status: DocumentStatus
    classification: str | None
    classification_confidence: float | None
    processing_attempts: int
    error_message: str | None
    created_at: datetime
    updated_at: datetime
    extractions: list[ExtractedField] = Field(default_factory=list)


class ClaimSummary(BaseModel):
    claim_id: str
    status: ClaimStatus
    document_count: int
    created_at: datetime
    updated_at: datetime


class ClaimDetails(ClaimSummary):
    documents: list[DocumentResponse]
    extracted_information: dict[str, list[ExtractedField]]
    fraud_findings: list["FraudFindingResponse"] = Field(default_factory=list)


class FraudDocumentReference(BaseModel):
    claim_id: str
    document_id: str
    page_number: int | None
    field_name: str | None = None


class FraudFindingResponse(BaseModel):
    finding_id: str
    fraud_flag: Literal[
        "duplicate_bill",
        "impossible_dates",
        "total_mismatch",
        "name_age_mismatch",
    ]
    severity: Literal["low", "medium", "high"]
    explanation: str
    document_references: list[FraudDocumentReference]
    extracted_values: dict[str, Any]
    confidence: float
    review_status: Literal["pending", "reviewed"]
    officer_outcome: Literal[
        "not_fraud",
        "confirmed_fraud",
        "escalated",
    ] | None
    review_note: str | None
    reviewed_at: datetime | None


class FraudReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Literal["not_fraud", "confirmed_fraud", "escalated"]
    review_note: str | None = Field(default=None, max_length=2000)


class ClaimCreated(BaseModel):
    claim_id: str
    status: ClaimStatus
    job_id: str
    document_ids: list[str]
    status_url: str


class JobError(BaseModel):
    document_id: str
    filename: str
    message: str


class JobResponse(BaseModel):
    job_id: str
    claim_id: str
    status: JobStatus
    progress: int
    total_documents: int
    processed_documents: int
    attempt_count: int
    error_message: str | None
    errors: list[JobError]
    created_at: datetime
    updated_at: datetime

"""Persistent claim, document, extraction, and processing-job models."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.db.base import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )


class Claim(TimestampMixin, Base):
    __tablename__ = "claims"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    status: Mapped[str] = mapped_column(String(20), default="queued", nullable=False)

    documents: Mapped[list["Document"]] = relationship(
        back_populates="claim", cascade="all, delete-orphan"
    )
    jobs: Mapped[list["ProcessingJob"]] = relationship(
        back_populates="claim", cascade="all, delete-orphan"
    )
    fraud_findings: Mapped[list["FraudFinding"]] = relationship(
        back_populates="claim", cascade="all, delete-orphan"
    )


class Document(TimestampMixin, Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("claim_id", "sha256", name="uq_document_claim_sha256"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    claim_id: Mapped[str] = mapped_column(
        ForeignKey("claims.id", ondelete="CASCADE"), index=True, nullable=False
    )
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(20), default="queued", nullable=False)
    classification: Mapped[str | None] = mapped_column(String(30))
    classification_confidence: Mapped[float | None] = mapped_column(Float)
    processing_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(String(500))

    claim: Mapped[Claim] = relationship(back_populates="documents")
    extractions: Mapped[list["ExtractionResult"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )
    pages: Mapped[list["DocumentPage"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )


class DocumentPage(TimestampMixin, Base):
    __tablename__ = "document_pages"
    __table_args__ = (
        UniqueConstraint("document_id", "page_number", name="uq_document_page_number"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    extraction_method: Mapped[str] = mapped_column(String(100), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)

    document: Mapped[Document] = relationship(back_populates="pages")


class ExtractionResult(TimestampMixin, Base):
    __tablename__ = "extraction_results"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    field_name: Mapped[str] = mapped_column(String(50), index=True, nullable=False)
    value: Mapped[Any] = mapped_column(JSON, nullable=False)
    source_page: Mapped[int] = mapped_column(Integer, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    method: Mapped[str] = mapped_column(String(100), nullable=False)

    document: Mapped[Document] = relationship(back_populates="extractions")


class ProcessingJob(TimestampMixin, Base):
    __tablename__ = "processing_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    claim_id: Mapped[str] = mapped_column(
        ForeignKey("claims.id", ondelete="CASCADE"), index=True, nullable=False
    )
    status: Mapped[str] = mapped_column(String(20), default="queued", nullable=False)
    progress: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_documents: Mapped[int] = mapped_column(Integer, nullable=False)
    processed_documents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(String(1000))
    errors: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list, nullable=False)

    claim: Mapped[Claim] = relationship(back_populates="jobs")


class AdjudicationRun(TimestampMixin, Base):
    __tablename__ = "adjudication_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    claim_id: Mapped[str | None] = mapped_column(
        ForeignKey("claims.id", ondelete="SET NULL"), index=True
    )
    endpoint: Mapped[str] = mapped_column(String(100), nullable=False)
    input_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class EvaluationSubmission(TimestampMixin, Base):
    __tablename__ = "evaluation_submissions"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    claim_id: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    policy_number: Mapped[str] = mapped_column(String(255), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    input_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="queued", nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    error_message: Mapped[str | None] = mapped_column(String(1000))
    ingestion_claim_id: Mapped[str] = mapped_column(String(36), nullable=False)


class FraudFinding(TimestampMixin, Base):
    __tablename__ = "fraud_findings"
    __table_args__ = (
        UniqueConstraint("claim_id", "evidence_key", name="uq_fraud_finding_claim_evidence"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    claim_id: Mapped[str] = mapped_column(
        ForeignKey("claims.id", ondelete="CASCADE"), index=True, nullable=False
    )
    fraud_flag: Mapped[str] = mapped_column(String(40), index=True, nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    document_references: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False
    )
    extracted_values: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    evidence_key: Mapped[str] = mapped_column(String(64), nullable=False)
    review_status: Mapped[str] = mapped_column(
        String(20), default="pending", nullable=False
    )
    officer_outcome: Mapped[str | None] = mapped_column(String(30))
    review_note: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    claim: Mapped[Claim] = relationship(back_populates="fraud_findings")


class PolicySource(TimestampMixin, Base):
    __tablename__ = "policy_sources"
    __table_args__ = (
        UniqueConstraint("source_reference", "sha256", name="uq_policy_source_file_hash"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    policy_name: Mapped[str] = mapped_column(String(200), nullable=False)
    policy_identifier: Mapped[str | None] = mapped_column(String(100), index=True)
    policy_plan: Mapped[str | None] = mapped_column(String(30), index=True)
    source_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    source_reference: Mapped[str] = mapped_column(String(500), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ingestion_status: Mapped[str] = mapped_column(
        String(20), default="ready", nullable=False
    )
    ingestion_warnings: Mapped[list[str]] = mapped_column(
        JSON, default=list, nullable=False
    )

    clauses: Mapped[list["PolicyClause"]] = relationship(
        back_populates="source", cascade="all, delete-orphan"
    )


class PolicyClause(TimestampMixin, Base):
    __tablename__ = "policy_clauses"
    __table_args__ = (
        UniqueConstraint(
            "policy_source_id",
            "clause_number",
            "page_number",
            name="uq_policy_clause_source_number_page",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    policy_source_id: Mapped[str] = mapped_column(
        ForeignKey("policy_sources.id", ondelete="CASCADE"), index=True, nullable=False
    )
    clause_number: Mapped[str] = mapped_column(String(20), index=True, nullable=False)
    section_number: Mapped[str] = mapped_column(String(20), nullable=False)
    section_heading: Mapped[str | None] = mapped_column(String(200))
    heading: Mapped[str | None] = mapped_column(String(250))
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    clause_text: Mapped[str] = mapped_column(Text, nullable=False)

    source: Mapped[PolicySource] = relationship(back_populates="clauses")


class PolicyReasoningRecord(TimestampMixin, Base):
    __tablename__ = "policy_reasoning_records"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    adjudication_run_id: Mapped[str] = mapped_column(
        ForeignKey("adjudication_runs.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )
    result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class CoreDecisionSubmission(TimestampMixin, Base):
    __tablename__ = "core_decision_submissions"
    __table_args__ = (
        UniqueConstraint(
            "claim_id",
            "submission_digest",
            name="uq_core_submission_claim_digest",
        ),
        UniqueConstraint(
            "claim_id",
            "adjudication_run_id",
            name="uq_core_submission_claim_run",
        ),
        UniqueConstraint("request_id", name="uq_core_submission_request_id"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    claim_id: Mapped[str] = mapped_column(
        ForeignKey("claims.id", ondelete="CASCADE"), index=True, nullable=False
    )
    adjudication_run_id: Mapped[str] = mapped_column(
        ForeignKey("adjudication_runs.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    submission_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    request_id: Mapped[str] = mapped_column(String(36), nullable=False)
    policy_number: Mapped[str | None] = mapped_column(String(255))
    officer_decision: Mapped[str] = mapped_column(String(20), nullable=False)
    officer_payable_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False
    )
    officer_remarks: Mapped[str | None] = mapped_column(Text)
    officer_confirmed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    status: Mapped[str] = mapped_column(String(30), default="pending", nullable=False)
    retry_eligible: Mapped[bool] = mapped_column(
        default=False, nullable=False
    )
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    core_reference_number: Mapped[str | None] = mapped_column(String(100))
    core_status: Mapped[str | None] = mapped_column(String(50))
    core_response: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    sanitized_error: Mapped[str | None] = mapped_column(String(1000))


class ApplicationUser(TimestampMixin, Base):
    __tablename__ = "application_users"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    username: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    session_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

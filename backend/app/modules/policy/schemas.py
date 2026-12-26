"""Validated policy retrieval, citation, and reasoning contracts."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class PolicyCitation(BaseModel):
    clause_id: str
    policy_name: str
    policy_identifier: str | None
    policy_source_id: str
    source_filename: str
    source_reference: str
    source_sha256: str
    section_number: str
    section_heading: str | None
    clause_number: str
    clause_heading: str | None
    page_number: int
    relevant_text: str


class PolicyFactEvidence(BaseModel):
    fact_id: str
    field_name: str
    value: Any
    source_document_id: str | None = None
    source_page: int | None = None
    confidence: float | None = None
    method: str | None = None


class ApplicablePolicyClause(BaseModel):
    citation: PolicyCitation
    why_applies: str
    supporting_evidence: list[PolicyFactEvidence] = Field(default_factory=list)


class PolicyReasoningResponse(BaseModel):
    status: Literal[
        "grounded",
        "insufficient_evidence",
        "provider_unavailable",
        "invalid_model_output",
    ]
    explanation: str
    applicable_clauses: list[ApplicablePolicyClause] = Field(default_factory=list)
    retrieved_clauses: list[PolicyCitation] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    review_required: bool
    query_required: bool
    provider: str | None = None
    model: str | None = None


class ClauseInterpretation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clause_id: str = Field(min_length=1, max_length=36)
    why_applies: str = Field(min_length=1, max_length=700)
    supporting_fact_ids: list[str] = Field(default_factory=list, max_length=20)


class PolicyReasoningModelOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    explanation: str = Field(min_length=1, max_length=1600)
    evidence_sufficient: bool
    applicable_clauses: list[ClauseInterpretation] = Field(
        default_factory=list, max_length=12
    )
    missing_information: list[str] = Field(default_factory=list, max_length=30)
    review_required: bool
    query_required: bool

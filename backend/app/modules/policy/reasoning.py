"""Evidence-constrained policy interpretation; deterministic calculations stay authoritative."""

import json
import logging
import re
from typing import Any, Literal, Protocol
from urllib.parse import urljoin

import httpx
import pymupdf
from pydantic import ValidationError
from sqlalchemy.orm import Session

from backend.app.core.config import Settings
from backend.app.core.object_storage import ObjectStorageError
from backend.app.db.models import PolicyClause, PolicySource
from backend.app.modules.adjudication.models import AdjudicationResult, Plan
from backend.app.modules.policy.ingestion import read_policy_source_bytes
from backend.app.modules.policy.retrieval import (
    PolicyRetrievalResult,
    retrieve_policy_clauses,
)
from backend.app.modules.policy.schemas import (
    ApplicablePolicyClause,
    PolicyCitation,
    PolicyFactEvidence,
    PolicyReasoningModelOutput,
    PolicyReasoningResponse,
)

logger = logging.getLogger(__name__)
_CLAUSE_MENTION_PATTERN = re.compile(
    r"(?:§|section|clause)\s*(\d{1,2}\.\d{1,2})",
    re.IGNORECASE,
)

_SYSTEM_PROMPT = """You are an insurance policy evidence interpreter for an officer.
Use only the supplied exact policy clause text, supplied fact records, and deterministic
rule summary. Never create clauses, limits, waiting periods, coverage conclusions, or
financial calculations. Do not calculate or restate any payable amount. Treat the
deterministic calculation as authoritative and do not modify it. If policy wording or
claim evidence does not support an interpretation, set evidence_sufficient=false,
return no applicable clauses, and explicitly state what is missing. For each applicable
clause, cite only its supplied clause_id and supporting_fact_ids. Return only JSON that
matches the requested schema."""


class PolicyReasoningProvider(Protocol):
    """Provider boundary for structured policy interpretation."""

    name: str

    def generate(self, payload: dict[str, Any]) -> str:
        """Return the provider's JSON response content."""


class OpenAICompatibleProvider:
    """Small synchronous client for OpenAI-compatible chat-completion endpoints."""

    name = "openai_compatible"

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def generate(self, payload: dict[str, Any]) -> str:
        if self._settings.llm_api_key is None:
            raise ValueError("LLM API key is not configured")
        endpoint = urljoin(
            f"{self._settings.llm_base_url.rstrip('/')}/",
            "chat/completions",
        )
        headers = {
            "Authorization": (
                f"Bearer {self._settings.llm_api_key.get_secret_value()}"
            ),
            "Content-Type": "application/json",
        }
        request_body = {
            "model": self._settings.llm_model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps(payload, ensure_ascii=True, default=str),
                },
            ],
        }
        with httpx.Client(timeout=self._settings.llm_timeout_seconds) as client:
            response = client.post(endpoint, headers=headers, json=request_body)
            response.raise_for_status()
        response_payload = response.json()
        try:
            content = response_payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as error:
            raise ValueError("LLM response did not contain structured message content") from error
        if not isinstance(content, str):
            raise ValueError("LLM response content must be a JSON string")
        return content


def validate_policy_citation(
    session: Session,
    citation: PolicyCitation,
    settings: Settings | None = None,
    source_bytes_cache: dict[str, bytes] | None = None,
) -> bool:
    """Check each citation against its persisted clause and the original PDF page."""
    source = session.get(PolicySource, citation.policy_source_id)
    clause = session.get(PolicyClause, citation.clause_id)
    if (
        source is None
        or clause is None
        or clause.policy_source_id != source.id
        or source.sha256 != citation.source_sha256
        or source.source_reference != citation.source_reference
        or source.policy_identifier != citation.policy_identifier
        or source.policy_name != citation.policy_name
        or source.source_filename != citation.source_filename
        or clause.clause_number != citation.clause_number
        or clause.page_number != citation.page_number
        or clause.clause_text != citation.relevant_text
    ):
        return False
    try:
        import hashlib

        if (
            source_bytes_cache is not None
            and source.source_reference in source_bytes_cache
        ):
            source_bytes = source_bytes_cache[source.source_reference]
        else:
            source_bytes = read_policy_source_bytes(
                source.source_reference,
                settings,
            )
            if source_bytes_cache is not None:
                source_bytes_cache[source.source_reference] = source_bytes
        if hashlib.sha256(source_bytes).hexdigest() != source.sha256:
            return False
        with pymupdf.open(stream=source_bytes, filetype="pdf") as document:
            if not 1 <= clause.page_number <= len(document):
                return False
            return clause.clause_text in document[clause.page_number - 1].get_text("text")
    except (OSError, ValueError, ObjectStorageError, pymupdf.FileDataError):
        logger.warning(
            "policy_citation_source_unavailable",
            extra={
                "policy_source_id": source.id,
                "clause_id": clause.id,
                "page_number": clause.page_number,
            },
        )
        return False


def _serializable_deterministic_summary(
    result: AdjudicationResult | None,
) -> dict[str, Any] | None:
    if result is None:
        return None
    return {
        "claim_type": result.claim_type.value,
        "policy_version": result.policy_version.value if result.policy_version else None,
        "decision": result.decision.value,
        "reason": result.reason,
        "review_reasons": list(result.review_reasons),
        "applied_rules": [
            {
                "rule": calculation.applied_rule,
                "policy_reference": calculation.policy_clause_ref,
                "explanation": calculation.explanation,
            }
            for calculation in result.calculations
        ],
    }


def _fact_payload(facts: list[PolicyFactEvidence]) -> list[dict[str, Any]]:
    # Do not send direct identifiers to an external language-model endpoint.
    excluded_fields = {
        "patient_name",
        "hospital_name",
        "member_id",
        "policy_number",
        "line_items",
    }
    return [
        fact.model_dump(mode="json")
        for fact in facts
        if fact.field_name not in excluded_fields
    ]


def _unavailable(
    *,
    retrieval: PolicyRetrievalResult,
    message: str,
    status: Literal[
        "grounded",
        "insufficient_evidence",
        "provider_unavailable",
        "invalid_model_output",
    ] = "provider_unavailable",
    provider: str | None = None,
    model: str | None = None,
    missing_information: list[str] | None = None,
) -> PolicyReasoningResponse:
    return PolicyReasoningResponse(
        status=status,
        explanation=message,
        retrieved_clauses=list(retrieval.citations),
        missing_information=missing_information or list(retrieval.missing_information),
        review_required=True,
        query_required=True,
        provider=provider,
        model=model,
    )


def reason_about_policy(
    session: Session,
    settings: Settings,
    *,
    policy_plan: Plan | None,
    policy_identifier: str | None,
    facts: list[PolicyFactEvidence],
    result: AdjudicationResult | None,
    question: str | None = None,
    diagnosis: str | None = None,
    provider: PolicyReasoningProvider | None = None,
) -> PolicyReasoningResponse:
    """Retrieve source-backed clauses and validate structured model references."""
    retrieval = retrieve_policy_clauses(
        session,
        policy_plan=policy_plan,
        policy_identifier=policy_identifier,
        result=result,
        question=question,
        diagnosis=diagnosis,
    )
    provider_name = provider.name if provider is not None else settings.llm_provider
    if retrieval.missing_information:
        return _unavailable(
            retrieval=retrieval,
            message="Policy evidence is insufficient to support an interpretation.",
            status="insufficient_evidence",
            provider=provider_name,
            model=settings.llm_model,
        )
    source_bytes_cache: dict[str, bytes] = {}
    invalid_citations = [
        citation
        for citation in retrieval.citations
        if not validate_policy_citation(
            session,
            citation,
            settings,
            source_bytes_cache,
        )
    ]
    if invalid_citations:
        logger.error(
            "policy_citation_validation_failed",
            extra={"clause_ids": [item.clause_id for item in invalid_citations]},
        )
        return _unavailable(
            retrieval=PolicyRetrievalResult(
                citations=(),
                missing_information=(
                    "One or more retrieved clauses could not be verified against the "
                    "original policy PDF.",
                ),
            ),
            message="Policy source verification failed; officer review is required.",
            status="insufficient_evidence",
            provider=provider_name,
            model=settings.llm_model,
        )

    if not settings.policy_reasoning_enabled:
        return _unavailable(
            retrieval=retrieval,
            message=(
                "Policy clauses were retrieved and source-verified, but LLM reasoning "
                "is disabled. Review the cited wording manually."
            ),
            provider=provider_name,
            model=settings.llm_model,
        )
    if provider is None:
        if settings.llm_provider != "openai_compatible" or settings.llm_api_key is None:
            return _unavailable(
                retrieval=retrieval,
                message=(
                    "Policy clauses were retrieved, but no supported, configured "
                    "reasoning provider is available."
                ),
                provider=provider_name,
                model=settings.llm_model,
            )
        provider = OpenAICompatibleProvider(settings)
        provider_name = provider.name

    provider_facts = [
        fact
        for fact in facts
        if fact.field_name
        not in {
            "patient_name",
            "hospital_name",
            "member_id",
            "policy_number",
            "line_items",
        }
    ]
    fact_by_id = {fact.fact_id: fact for fact in provider_facts}
    payload = {
        "policy_question": question,
        "policy_clauses": [citation.model_dump(mode="json") for citation in retrieval.citations],
        "claim_facts": _fact_payload(provider_facts),
        "deterministic_adjudication": _serializable_deterministic_summary(result),
        "response_schema": {
            "explanation": "string",
            "evidence_sufficient": "boolean",
            "applicable_clauses": [
                {
                    "clause_id": "one supplied policy clause ID",
                    "why_applies": "string",
                    "supporting_fact_ids": ["IDs from supplied claim_facts"],
                }
            ],
            "missing_information": ["string"],
            "review_required": "boolean",
            "query_required": "boolean",
        },
    }
    try:
        raw_output = provider.generate(payload)
    except (httpx.HTTPError, ValueError) as error:
        logger.warning(
            "policy_reasoning_provider_failed",
            extra={"provider": provider_name, "error_type": type(error).__name__},
        )
        return _unavailable(
            retrieval=retrieval,
            message="Policy reasoning provider is unavailable; officer review is required.",
            provider=provider_name,
            model=settings.llm_model,
        )

    try:
        parsed = PolicyReasoningModelOutput.model_validate(json.loads(raw_output))
    except (json.JSONDecodeError, ValidationError, TypeError) as error:
        logger.warning(
            "policy_reasoning_output_invalid",
            extra={"provider": provider_name, "error_type": type(error).__name__},
        )
        return _unavailable(
            retrieval=retrieval,
            message=(
                "Policy reasoning output did not match the required evidence schema; "
                "officer review is required."
            ),
            status="invalid_model_output",
            provider=provider_name,
            model=settings.llm_model,
        )

    citation_by_id = {citation.clause_id: citation for citation in retrieval.citations}
    allowed_fact_ids = set(fact_by_id)
    if any(
        item.clause_id not in citation_by_id
        or not item.supporting_fact_ids
        or not set(item.supporting_fact_ids).issubset(allowed_fact_ids)
        for item in parsed.applicable_clauses
    ):
        logger.warning(
            "policy_reasoning_references_unretrieved_evidence",
            extra={"provider": provider_name},
        )
        return _unavailable(
            retrieval=retrieval,
            message=(
                "Policy reasoning referenced evidence that was not supplied; "
                "officer review is required."
            ),
            status="invalid_model_output",
            provider=provider_name,
            model=settings.llm_model,
        )

    applicable = [
        ApplicablePolicyClause(
            citation=citation_by_id[item.clause_id],
            why_applies=item.why_applies,
            supporting_evidence=[
                fact_by_id[fact_id] for fact_id in item.supporting_fact_ids
            ],
        )
        for item in parsed.applicable_clauses
    ]
    allowed_clause_numbers = {
        citation.clause_number for citation in retrieval.citations
    }
    generated_text = [
        parsed.explanation,
        *(item.why_applies for item in parsed.applicable_clauses),
    ]
    if any(
        clause_number not in allowed_clause_numbers
        for text in generated_text
        for clause_number in _CLAUSE_MENTION_PATTERN.findall(text)
    ):
        return _unavailable(
            retrieval=retrieval,
            message=(
                "Policy reasoning mentioned a clause that was not retrieved; "
                "officer review is required."
            ),
            status="invalid_model_output",
            provider=provider_name,
            model=settings.llm_model,
        )
    if not parsed.evidence_sufficient:
        return PolicyReasoningResponse(
            status="insufficient_evidence",
            explanation=parsed.explanation,
            applicable_clauses=[],
            retrieved_clauses=list(retrieval.citations),
            missing_information=parsed.missing_information,
            review_required=True,
            query_required=True,
            provider=provider_name,
            model=settings.llm_model,
        )
    if not parsed.applicable_clauses:
        return _unavailable(
            retrieval=retrieval,
            message=(
                "The model did not provide a clause-backed interpretation; "
                "officer review is required."
            ),
            status="invalid_model_output",
            provider=provider_name,
            model=settings.llm_model,
        )

    result_requires_review = bool(result and result.review_reasons)
    result_requires_query = bool(result and result.decision.value == "query")
    return PolicyReasoningResponse(
        status="grounded",
        explanation=parsed.explanation,
        applicable_clauses=applicable,
        retrieved_clauses=list(retrieval.citations),
        missing_information=parsed.missing_information,
        review_required=parsed.review_required or result_requires_review,
        query_required=parsed.query_required or result_requires_query,
        provider=provider_name,
        model=settings.llm_model,
    )

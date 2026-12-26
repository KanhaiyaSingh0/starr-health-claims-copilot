"""Policy clause lookup constrained to an explicit plan or policy identifier."""

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.db.models import PolicyClause, PolicySource
from backend.app.modules.adjudication.models import AdjudicationResult, Plan
from backend.app.modules.policy.schemas import PolicyCitation

_TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
_STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in",
    "is", "it", "of", "on", "or", "the", "this", "to", "was", "with",
    "claim", "coverage", "policy",
}


@dataclass(frozen=True)
class PolicyRetrievalResult:
    citations: tuple[PolicyCitation, ...]
    missing_information: tuple[str, ...]


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in _TOKEN_PATTERN.findall(value.casefold())
        if len(token) > 1 and token not in _STOP_WORDS
    }


def _to_citation(source: PolicySource, clause: PolicyClause) -> PolicyCitation:
    return PolicyCitation(
        clause_id=clause.id,
        policy_name=source.policy_name,
        policy_identifier=source.policy_identifier,
        policy_source_id=source.id,
        source_filename=source.source_filename,
        source_reference=source.source_reference,
        source_sha256=source.sha256,
        section_number=clause.section_number,
        section_heading=clause.section_heading,
        clause_number=clause.clause_number,
        clause_heading=clause.heading,
        page_number=clause.page_number,
        relevant_text=clause.clause_text,
    )


def _query_terms(
    result: AdjudicationResult | None,
    question: str | None,
    diagnosis: str | None,
) -> tuple[set[str], set[str]]:
    text_parts = [part for part in (question, diagnosis) if part]
    exact_clause_numbers: set[str] = set()
    if result is not None:
        text_parts.extend([result.reason, *result.review_reasons])
        for calculation in result.calculations:
            text_parts.extend([calculation.applied_rule, calculation.explanation])
            exact_clause_numbers.update(
                re.findall(r"§\s*(\d{1,2}\.\d{1,2})", calculation.policy_clause_ref)
            )
        for reference in result.clause_references:
            if not reference.reference_id.startswith("m7:"):
                exact_clause_numbers.update(
                    re.findall(r"§\s*(\d{1,2}\.\d{1,2})", reference.clause)
                )
    return _tokens(" ".join(text_parts)), exact_clause_numbers


def _has_annexure_gap(source: PolicySource) -> bool:
    # The supplied policy files refer to Annexure II, but it is not among the
    # ingested policy sources. This warning is not treated as a policy clause.
    return any("annexure ii" in warning.casefold() for warning in source.ingestion_warnings)


def retrieve_policy_clauses(
    session: Session,
    *,
    policy_plan: Plan | None,
    policy_identifier: str | None,
    result: AdjudicationResult | None = None,
    question: str | None = None,
    diagnosis: str | None = None,
    limit: int = 12,
) -> PolicyRetrievalResult:
    """Retrieve source clauses only after a non-ambiguous policy is identified."""
    if policy_plan is None and not policy_identifier:
        return PolicyRetrievalResult(
            (),
            ("An explicit policy plan or policy identifier is required.",),
        )

    query = select(PolicySource).options(selectinload(PolicySource.clauses))
    normalized_identifier = (
        policy_identifier.strip().upper() if policy_identifier else None
    )
    if normalized_identifier:
        query = query.where(PolicySource.policy_identifier == normalized_identifier)
    if policy_plan is not None:
        query = query.where(PolicySource.policy_plan == policy_plan.value)
    sources = list(session.scalars(query).unique())
    if not sources:
        return PolicyRetrievalResult(
            (),
            ("No supplied policy source matches the requested identifier and plan.",),
        )
    if len(sources) > 1:
        signatures = {
            (
                source.policy_name,
                source.policy_identifier,
                source.policy_plan,
                source.sha256,
            )
            for source in sources
        }
        if len(signatures) > 1:
            message = (
                "The policy identifier is shared by multiple plans; an explicit "
                "plan is required to select policy wording."
                if policy_plan is None
                else "Multiple policy sources match; an exact policy identifier is "
                "required to select wording."
            )
            return PolicyRetrievalResult((), (message,))
        sources = sources[:1]

    tokens, exact_clause_numbers = _query_terms(result, question, diagnosis)
    ranked: list[tuple[int, str, PolicySource, PolicyClause]] = []
    for source in sources:
        for clause in source.clauses:
            clause_tokens = _tokens(
                " ".join(
                    value
                    for value in (
                        clause.section_heading or "",
                        clause.heading or "",
                        clause.clause_text,
                    )
                )
            )
            exact_match = clause.clause_number in exact_clause_numbers
            overlap = len(tokens & clause_tokens)
            score = (100 if exact_match else 0) + overlap
            if score:
                ranked.append((score, clause.clause_number, source, clause))

    ranked.sort(key=lambda row: (-row[0], row[1], row[2].source_filename))
    citations = tuple(
        _to_citation(source, clause)
        for _, _, source, clause in ranked[:limit]
    )
    missing: list[str] = []
    if not citations:
        missing.append(
            "No supplied policy clause supports the requested interpretation."
        )
    if any(_has_annexure_gap(source) for source in sources):
        if question and "annexure" in question.casefold():
            missing.append(
                "Annexure II is referenced by the supplied wording but was not included "
                "in the available policy source documents."
            )
    return PolicyRetrievalResult(citations, tuple(missing))

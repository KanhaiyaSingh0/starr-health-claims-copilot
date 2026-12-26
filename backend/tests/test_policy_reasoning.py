"""Policy clause ingestion, retrieval, and structured reasoning tests."""

import json
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import select

from backend.app.core.config import Settings
from backend.app.db.models import PolicyClause, PolicySource
from backend.app.db.session import get_session_factory, initialize_database
from backend.app.modules.adjudication.models import Plan
from backend.app.modules.adjudication.engine import adjudicate
from backend.app.modules.policy.ingestion import (
    DEFAULT_POLICY_DIR,
    extract_policy_clauses,
    ingest_policy_directory,
)
from backend.app.modules.policy.reasoning import (
    reason_about_policy,
    validate_policy_citation,
)
from backend.app.modules.policy.retrieval import retrieve_policy_clauses
from backend.app.modules.policy.schemas import PolicyFactEvidence


@pytest.fixture
def policy_session(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'policies.db').as_posix()}",
        upload_dir=tmp_path / "uploads",
    )
    initialize_database(settings)
    session = get_session_factory(settings.database_url)()
    try:
        yield session, settings
    finally:
        session.close()


class StructuredProvider:
    name = "test-provider"

    def __init__(self, *, valid_references: bool = True) -> None:
        self.valid_references = valid_references
        self.payload: dict | None = None

    def generate(self, payload: dict) -> str:
        self.payload = payload
        clause = payload["policy_clauses"][0]
        fact = payload["claim_facts"][0]
        return json.dumps(
            {
                "explanation": "The supplied claim fact is considered under the cited wording.",
                "evidence_sufficient": True,
                "applicable_clauses": [
                    {
                        "clause_id": (
                            clause["clause_id"]
                            if self.valid_references
                            else "not-retrieved"
                        ),
                        "why_applies": "The policy text addresses the supplied claim fact.",
                        "supporting_fact_ids": [fact["fact_id"]],
                    }
                ],
                "missing_information": [],
                "review_required": False,
                "query_required": False,
            }
        )


def test_policy_ingestion_preserves_clause_page_hash_and_is_idempotent(
    policy_session,
) -> None:
    session, _settings = policy_session

    first = ingest_policy_directory(session)
    sources = list(session.scalars(select(PolicySource)))
    clauses = list(session.scalars(select(PolicyClause)))

    assert DEFAULT_POLICY_DIR.is_dir()
    assert first.source_count == 3
    assert len(sources) == 3
    assert first.clause_count == len(clauses) > 0
    smart = next(source for source in sources if source.policy_plan == Plan.SMART.value)
    assert smart.policy_name == "Starr Smart Health"
    assert smart.policy_identifier == "STHHLIP26001V05"
    assert smart.page_count == 1
    assert smart.ingestion_status == "partial"
    assert any("Annexure II" in warning for warning in smart.ingestion_warnings)

    second = ingest_policy_directory(session)
    assert second.source_count == 3
    assert second.clause_count == first.clause_count
    assert len(list(session.scalars(select(PolicySource)))) == 3

    room_clause = session.scalar(
        select(PolicyClause).where(
            PolicyClause.policy_source_id == smart.id,
            PolicyClause.clause_number == "4.1",
        )
    )
    assert room_clause is not None
    assert room_clause.page_number == 1
    assert "Room rent limit" in room_clause.clause_text


def test_policy_clause_parser_keeps_page_provenance_and_section_boundaries() -> None:
    page_texts = [
        "1. General\n1.1 Definitions. First clause.\n2. Benefits\n2.1 Room limit. Second clause."
    ]

    clauses, warnings = extract_policy_clauses(page_texts)

    assert warnings == []
    assert [(item.clause_number, item.section_number, item.page_number) for item in clauses] == [
        ("1.1", "1", 1),
        ("2.1", "2", 1),
    ]
    assert clauses[0].clause_text == "1.1 Definitions. First clause."
    assert clauses[1].section_heading == "Benefits"


def test_policy_clause_parser_reports_pages_without_extractable_clauses() -> None:
    clauses, warnings = extract_policy_clauses(["", "Unnumbered policy text"])

    assert clauses == []
    assert warnings == [
        "Page 1 has no extractable text.",
        "Page 2 contains no recognizable clause numbers.",
    ]


@pytest.mark.parametrize(
    ("plan", "question", "expected_clause"),
    [
        (Plan.FAMILY, "room rent limit", "4.1"),
        (Plan.SMART, "age based co-pay", "6.1"),
        (Plan.FAMILY, "initial waiting period", "3.1"),
        (Plan.SENIOR, "cataract sub-limit", "4.3"),
        (Plan.FAMILY, "non-payable items", "5.1"),
        (Plan.FAMILY, "day-care treatment", "1.1"),
    ],
)
def test_retrieval_returns_actual_relevant_policy_clauses(
    policy_session, plan: Plan, question: str, expected_clause: str
) -> None:
    session, _settings = policy_session

    retrieval = retrieve_policy_clauses(
        session,
        policy_plan=plan,
        policy_identifier=None,
        question=question,
    )

    assert retrieval.citations
    assert expected_clause in {citation.clause_number for citation in retrieval.citations}
    for citation in retrieval.citations:
        assert validate_policy_citation(session, citation)
        source_path = Path(citation.source_reference)
        assert source_path.name == citation.source_filename


def test_shared_policy_identifier_requires_an_explicit_plan(policy_session) -> None:
    session, _settings = policy_session

    retrieval = retrieve_policy_clauses(
        session,
        policy_plan=None,
        policy_identifier="STHHLIP26001V06",
        question="waiting period",
    )

    assert retrieval.citations == ()
    assert any("shared by multiple plans" in item for item in retrieval.missing_information)


def test_missing_policy_identifier_and_unsupported_question_require_review(
    policy_session,
) -> None:
    session, settings = policy_session
    no_identifier = reason_about_policy(
        session,
        settings,
        policy_plan=None,
        policy_identifier=None,
        facts=[],
        result=None,
    )
    unsupported = reason_about_policy(
        session,
        settings,
        policy_plan=Plan.SMART,
        policy_identifier=None,
        facts=[],
        result=None,
        question="experimental gene therapy coverage",
    )

    assert no_identifier.status == "insufficient_evidence"
    assert no_identifier.query_required
    assert unsupported.status == "insufficient_evidence"
    assert unsupported.applicable_clauses == []
    assert "No supplied policy clause supports" in unsupported.missing_information[0]


def test_annexure_ii_question_reports_missing_source_evidence(policy_session) -> None:
    session, _settings = policy_session

    retrieval = retrieve_policy_clauses(
        session,
        policy_plan=Plan.FAMILY,
        policy_identifier=None,
        question="day-care procedures listed in Annexure II",
    )

    assert any(citation.clause_number == "1.1" for citation in retrieval.citations)
    assert any("Annexure II" in item for item in retrieval.missing_information)


def test_m7_network_rule_is_not_fabricated_as_a_policy_pdf_citation(
    policy_session, adjudication_input_factory
) -> None:
    session, _settings = policy_session
    result = adjudicate(
        adjudication_input_factory(
            policy_plan=Plan.SENIOR,
            discharge_summary_text="Ordinary inpatient admission",
            admission_date=date(2027, 1, 1),
            discharge_date=date(2027, 1, 3),
            network_status=False,
        )
    )

    retrieval = retrieve_policy_clauses(
        session,
        policy_plan=Plan.SENIOR,
        policy_identifier=None,
        result=result,
        question="non-network co-pay",
    )

    assert any(reference.reference_id == "m7:M7.B" for reference in result.clause_references)
    assert any(citation.clause_number == "6.1" for citation in retrieval.citations)
    assert all(citation.clause_number != "M7.B" for citation in retrieval.citations)
    assert all(validate_policy_citation(session, citation) for citation in retrieval.citations)


def test_mocked_reasoning_only_returns_validated_citations_and_fact_ids(
    policy_session,
) -> None:
    session, settings = policy_session
    settings.policy_reasoning_enabled = True
    facts = [
        PolicyFactEvidence(
            fact_id="request:room_type",
            field_name="room_type",
            value="normal",
            method="officer_supplied",
        ),
        PolicyFactEvidence(
            fact_id="request:patient_name",
            field_name="patient_name",
            value="Sensitive Synthetic Name",
        ),
        PolicyFactEvidence(
            fact_id="request:line_items",
            field_name="line_items",
            value="Sensitive free-text bill description",
        ),
    ]
    provider = StructuredProvider()

    response = reason_about_policy(
        session,
        settings,
        policy_plan=Plan.FAMILY,
        policy_identifier=None,
        facts=facts,
        result=None,
        question="room rent limit",
        provider=provider,
    )

    assert response.status == "grounded"
    assert response.applicable_clauses[0].citation.clause_number == "4.1"
    assert validate_policy_citation(session, response.applicable_clauses[0].citation)
    assert response.applicable_clauses[0].supporting_evidence[0].fact_id == "request:room_type"
    assert provider.payload is not None
    assert "Sensitive Synthetic Name" not in json.dumps(provider.payload)
    assert "Sensitive free-text bill description" not in json.dumps(provider.payload)


def test_unretrieved_model_clause_is_rejected(policy_session) -> None:
    session, settings = policy_session
    settings.policy_reasoning_enabled = True

    response = reason_about_policy(
        session,
        settings,
        policy_plan=Plan.FAMILY,
        policy_identifier=None,
        facts=[
            PolicyFactEvidence(
                fact_id="request:age",
                field_name="age_at_admission",
                value=45,
            )
        ],
        result=None,
        question="room rent limit",
        provider=StructuredProvider(valid_references=False),
    )

    assert response.status == "invalid_model_output"
    assert response.applicable_clauses == []
    assert response.review_required


def test_missing_annexure_evidence_requires_review_before_llm_call(policy_session) -> None:
    session, settings = policy_session
    provider = StructuredProvider()

    response = reason_about_policy(
        session,
        settings,
        policy_plan=Plan.FAMILY,
        policy_identifier=None,
        facts=[],
        result=None,
        question="day-care procedures listed in Annexure II",
        provider=provider,
    )

    assert response.status == "insufficient_evidence"
    assert response.query_required
    assert provider.payload is None
    assert any("Annexure II" in item for item in response.missing_information)


def test_generated_clause_not_in_retrieval_is_rejected(policy_session) -> None:
    session, settings = policy_session
    settings.policy_reasoning_enabled = True

    class UnsupportedClauseProvider(StructuredProvider):
        def generate(self, payload: dict) -> str:
            output = json.loads(super().generate(payload))
            output["explanation"] = "Section 9.9 changes the room-rent calculation."
            return json.dumps(output)

    response = reason_about_policy(
        session,
        settings,
        policy_plan=Plan.FAMILY,
        policy_identifier=None,
        facts=[
            PolicyFactEvidence(
                fact_id="request:room_type",
                field_name="room_type",
                value="normal",
            )
        ],
        result=None,
        question="room rent limit",
        provider=UnsupportedClauseProvider(),
    )

    assert response.status == "invalid_model_output"
    assert response.applicable_clauses == []


def test_missing_policy_pdf_invalidates_persisted_citation(policy_session, tmp_path) -> None:
    session, _settings = policy_session
    citation = retrieve_policy_clauses(
        session,
        policy_plan=Plan.SMART,
        policy_identifier=None,
        question="room rent limit",
    ).citations[0]
    path = Path(citation.source_reference)
    assert path.is_file()
    original_reference = citation.source_reference
    citation.source_reference = (tmp_path / "missing.pdf").as_posix()
    assert not validate_policy_citation(session, citation)
    citation.source_reference = original_reference


def test_reasoning_persists_separately_from_deterministic_api_result(
    client_factory,
) -> None:
    client, _settings = client_factory(evaluation_api_enabled=True)
    request = {
        "policy_plan": "senior",
        "policy_question": "age-based co-pay",
        "admission_date": "2027-01-01",
        "discharge_date": "2027-01-03",
        "diagnosis": "acute infection",
        "line_items": [
            {
                "description": "Pharmacy",
                "category": "pharmacy",
                "amount": "50000",
            }
        ],
        "policy_start_date": "2025-01-01",
        "illness_onset_date": "2026-12-01",
        "is_accident": False,
        "age_at_admission": 70,
        "sum_insured": "500000",
        "available_sum_insured": "500000",
        "network_status": False,
        "cosmetic_treatment": False,
        "self_inflicted_injury": False,
        "treatment_outside_india": False,
        "documents_consistent": True,
    }
    with client:
        response = client.post("/api/eval/claims", json=request)
        assert response.status_code == 200
        created = response.json()
        assert created["result"]["payable_amount"] == "35000.00"
        assert created["policy_reasoning"]["status"] == "provider_unavailable"
        assert any(
            citation["clause_number"] == "6.1"
            for citation in created["policy_reasoning"]["retrieved_clauses"]
        )

        fetched = client.get(created["status_url"])
        assert fetched.status_code == 200
        assert fetched.json()["policy_reasoning"] == created["policy_reasoning"]
        assert fetched.json()["result"]["payable_amount"] == "35000.00"

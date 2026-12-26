"""Synthetic tests for deterministic fraud signals and officer review."""

from hashlib import sha256 as hash_sha256
from uuid import uuid4
from sqlalchemy import select

from backend.app.db.models import (
    Claim,
    Document,
    DocumentPage,
    EvaluationSubmission,
    ExtractionResult,
    FraudFinding,
)
from backend.app.db.session import get_session_factory
from backend.app.modules.evaluation_hook import processing as hook_processing
from backend.app.modules.evaluation_hook import remote_files
from backend.app.modules.fraud_detection.analyzer import analyze_claim
from backend.app.modules.fraud_detection.service import analyze_and_persist_claim


def _document(
    claim_id: str,
    *,
    sha256: str | None = None,
    classification: str | None = "bill",
    text: str = "",
    fields: dict[str, list[object]] | None = None,
) -> Document:
    document_id = str(uuid4())
    document = Document(
        id=document_id,
        claim_id=claim_id,
        original_filename=f"{document_id}.pdf",
        content_type="application/pdf",
        file_size=100,
        sha256=sha256 or hash_sha256(document_id.encode()).hexdigest(),
        storage_path=f"claims/{claim_id}/{document_id}.pdf",
        status="ready",
        classification=classification,
    )
    document.pages.append(
        DocumentPage(
            page_number=1,
            text=text,
            extraction_method="native_pdf_text",
            confidence=1.0,
        )
    )
    for field_name, values in (fields or {}).items():
        for value in values:
            document.extractions.append(
                ExtractionResult(
                    field_name=field_name,
                    value=value,
                    source_page=1,
                    confidence=0.9,
                    method="label_regex:native_pdf_text",
                )
            )
    return document


def _claim(claim_id: str, *documents: Document) -> Claim:
    claim = Claim(id=claim_id, status="ready")
    claim.documents.extend(documents)
    return claim


def test_identical_document_across_claims_flags_both_but_same_claim_repeat_does_not() -> None:
    left_id, right_id = str(uuid4()), str(uuid4())
    shared_hash = "a" * 64
    left_doc = _document(left_id, sha256=shared_hash)
    right_doc = _document(right_id, sha256=shared_hash)
    left = _claim(left_id, left_doc)
    right = _claim(right_id, right_doc)

    findings = analyze_claim(left, [right_doc])
    assert len(findings) == 2
    assert {item.claim_id for item in findings} == {left_id, right_id}
    assert {item.fraud_flag for item in findings} == {"duplicate_bill"}
    assert {ref["document_id"] for ref in findings[0].document_references} == {
        left_doc.id,
        right_doc.id,
    }
    assert {item.claim_id for item in analyze_claim(right, [left_doc])} == {
        left_id,
        right_id,
    }
    assert analyze_claim(_claim(left_id, left_doc), [left_doc]) == []


def test_identical_non_bill_documents_are_not_labeled_as_duplicate_bills() -> None:
    left_id, right_id = str(uuid4()), str(uuid4())
    shared_hash = "b" * 64
    left_doc = _document(left_id, sha256=shared_hash, classification="ID")
    right_doc = _document(right_id, sha256=shared_hash, classification="ID")
    assert analyze_claim(_claim(left_id, left_doc), [right_doc]) == []


def test_matching_bill_number_across_claims_is_flagged() -> None:
    left_id, right_id = str(uuid4()), str(uuid4())
    left_doc = _document(left_id, fields={"bill_number": ["INV-001/25"]})
    right_doc = _document(right_id, fields={"bill_number": ["inv 001 25"]})

    findings = analyze_claim(_claim(left_id, left_doc), [right_doc])

    current_findings = [item for item in findings if item.claim_id == left_id]
    assert len(current_findings) == 1
    assert current_findings[0].fraud_flag == "duplicate_bill"
    assert current_findings[0].extracted_values["bill_numbers"] == [
        "INV-001/25",
        "inv 001 25",
    ]


def test_matching_complete_bill_details_across_claims_are_flagged() -> None:
    left_id, right_id = str(uuid4()), str(uuid4())
    facts = {
        "hospital_name": ["City Hospital"],
        "bill_date": ["2026-03-01"],
        "total_billed": [300.0],
        "patient_name": ["Asha Patel"],
    }
    left_doc = _document(left_id, fields=facts)
    right_doc = _document(right_id, fields=facts)

    findings = analyze_claim(_claim(left_id, left_doc), [right_doc])

    assert findings[0].fraud_flag == "duplicate_bill"
    assert "matching hospital" in findings[0].explanation
    assert {
        reference["field_name"] for reference in findings[0].document_references
    } == {"hospital_name", "bill_date", "total_billed", "patient_name"}


def test_discharge_before_admission_is_flagged_and_valid_dates_are_not() -> None:
    claim_id = str(uuid4())
    impossible = _claim(
        claim_id,
        _document(
            claim_id,
            classification="discharge",
            fields={
                "admission_date": ["2026-04-02"],
                "discharge_date": ["2026-04-01"],
            },
        ),
    )
    valid = _claim(
        str(uuid4()),
        _document(
            str(uuid4()),
            classification="discharge",
            fields={
                "admission_date": ["2026-04-01"],
                "discharge_date": ["2026-04-02"],
            },
        ),
    )
    # Ensure the synthetic document is associated with the same claim ID.
    valid.documents[0].claim_id = valid.id

    assert "impossible_dates" in {
        finding.fraud_flag for finding in analyze_claim(impossible)
    }
    assert analyze_claim(valid) == []


def test_missing_dates_do_not_create_impossible_date_findings() -> None:
    claim_id = str(uuid4())
    claim = _claim(claim_id, _document(claim_id, fields={"patient_name": ["Asha"]}))
    assert analyze_claim(claim) == []


def test_bill_date_outside_documented_treatment_period_is_flagged() -> None:
    claim_id = str(uuid4())
    claim = _claim(
        claim_id,
        _document(
            claim_id,
            classification="discharge",
            fields={
                "admission_date": ["2026-04-01"],
                "discharge_date": ["2026-04-03"],
            },
        ),
        _document(
            claim_id,
            classification="bill",
            fields={"bill_date": ["2026-04-10"]},
        ),
    )
    findings = analyze_claim(claim)
    assert any(
        finding.fraud_flag == "impossible_dates"
        and finding.extracted_values.get("bill_date") == "2026-04-10"
        for finding in findings
    )


def test_bill_total_matches_line_items_without_fraud_finding() -> None:
    claim_id = str(uuid4())
    doc = _document(
        claim_id,
        text="Room charge  100.00\nMedicines  200.00\nTotal Billed: 300.00",
        fields={
            "total_billed": [300.0],
            "line_items": [
                {"description": "Room charge", "amount": 100.0},
                {"description": "Medicines", "amount": 200.0},
            ],
        },
    )
    assert analyze_claim(_claim(claim_id, doc)) == []


def test_bill_total_mismatch_reports_decimal_difference_and_provenance() -> None:
    claim_id = str(uuid4())
    doc = _document(
        claim_id,
        text="Room charge  100.00\nMedicines  200.00\nTotal Billed: 350.00",
        fields={
            "total_billed": [350.0],
            "line_items": [
                {"description": "Room charge", "amount": 100.0},
                {"description": "Medicines", "amount": 200.0},
            ],
        },
    )

    finding = analyze_claim(_claim(claim_id, doc))[0]

    assert finding.fraud_flag == "total_mismatch"
    assert finding.extracted_values == {
        "expected_total": "300.00",
        "extracted_total": "350.00",
        "difference": "50.00",
        "tolerance": "0.01",
    }
    assert {ref["page_number"] for ref in finding.document_references} == {1}


def test_bill_total_rounds_to_paise_and_respects_tolerance() -> None:
    claim_id = str(uuid4())
    doc = _document(
        claim_id,
        text="Room charge  100.00\nMedicines  200.00\nTotal Billed: 300.01",
        fields={
            "total_billed": [300.01],
            "line_items": [
                {"description": "Room charge", "amount": 100.0},
                {"description": "Medicines", "amount": 200.0},
            ],
        },
    )
    assert analyze_claim(_claim(claim_id, doc)) == []


def test_incomplete_line_item_extraction_does_not_flag_total_mismatch() -> None:
    claim_id = str(uuid4())
    doc = _document(
        claim_id,
        text="Room charge  100.00\nMedicines 200.00\nTotal Billed: 350.00",
        fields={
            "total_billed": [350.0],
            "line_items": [{"description": "Room charge", "amount": 100.0}],
        },
    )
    assert analyze_claim(_claim(claim_id, doc)) == []


def test_failed_document_processing_suppresses_claim_total_mismatch() -> None:
    claim_id = str(uuid4())
    bill = _document(
        claim_id,
        text="Room charge  100.00\nMedicines  200.00\nTotal Billed: 350.00",
        fields={
            "total_billed": [350.0],
            "line_items": [
                {"description": "Room charge", "amount": 100.0},
                {"description": "Medicines", "amount": 200.0},
            ],
        },
    )
    failed = _document(claim_id, classification=None)
    failed.status = "failed"
    claim = _claim(claim_id, bill, failed)
    assert not any(
        finding.fraud_flag == "total_mismatch" for finding in analyze_claim(claim)
    )


def test_multiple_reported_totals_are_treated_as_ambiguous() -> None:
    claim_id = str(uuid4())
    first = _document(
        claim_id,
        text="Room charge  100.00\nTotal Billed: 100.00",
        fields={
            "total_billed": [100.0],
            "line_items": [{"description": "Room charge", "amount": 100.0}],
        },
    )
    second = _document(
        claim_id,
        text="Medicines  100.00\nTotal Billed: 100.00",
        fields={
            "total_billed": [100.0],
            "line_items": [{"description": "Medicines", "amount": 100.0}],
        },
    )
    assert analyze_claim(_claim(claim_id, first, second)) == []


def test_matching_names_and_ocr_variation_are_not_flagged() -> None:
    claim_id = str(uuid4())
    claim = _claim(
        claim_id,
        _document(claim_id, classification="ID", fields={"patient_name": ["Maria J. Doe"]}),
        _document(claim_id, classification="bill", fields={"patient_name": ["Maria Jane Doe"]}),
    )
    assert analyze_claim(claim) == []


def test_meaningful_name_and_age_conflicts_are_reported_with_sources() -> None:
    claim_id = str(uuid4())
    claim = _claim(
        claim_id,
        _document(
            claim_id,
            classification="ID",
            fields={"patient_name": ["Asha Patel"], "patient_age": [35]},
        ),
        _document(
            claim_id,
            classification="discharge",
            fields={"patient_name": ["Ravi Kumar"], "patient_age": [48]},
        ),
    )

    finding = analyze_claim(claim)[0]

    assert finding.fraud_flag == "name_age_mismatch"
    assert finding.extracted_values["patient_ages"] == [35, 48]
    assert {
        reference["document_id"] for reference in finding.document_references
    } == {document.id for document in claim.documents}


def test_missing_age_or_date_of_birth_is_not_flagged() -> None:
    claim_id = str(uuid4())
    claim = _claim(
        claim_id,
        _document(claim_id, fields={"patient_name": ["Asha Patel"]}),
        _document(claim_id, classification="discharge", fields={"patient_name": ["Asha Patel"]}),
    )
    assert analyze_claim(claim) == []


def test_conflicting_dates_of_birth_are_reported() -> None:
    claim_id = str(uuid4())
    claim = _claim(
        claim_id,
        _document(claim_id, classification="ID", fields={"patient_dob": ["1980-01-01"]}),
        _document(
            claim_id,
            classification="discharge",
            fields={"patient_dob": ["1990-01-01"]},
        ),
    )
    findings = analyze_claim(claim)
    assert len(findings) == 1
    assert findings[0].fraud_flag == "name_age_mismatch"
    assert findings[0].extracted_values["patient_dates_of_birth"] == [
        "1980-01-01",
        "1990-01-01",
    ]


def test_officer_can_review_a_persisted_finding_through_claim_api(
    client_factory,
) -> None:
    client, settings = client_factory()
    with client:
        claim_id = str(uuid4())
        document = _document(
            claim_id,
            text="Room charge  100.00\nMedicines  200.00\nTotal Billed: 350.00",
            fields={
                "total_billed": [350.0],
                "line_items": [
                    {"description": "Room charge", "amount": 100.0},
                    {"description": "Medicines", "amount": 200.0},
                ],
            },
        )
        with get_session_factory(settings.database_url)() as session:
            claim = _claim(claim_id, document)
            session.add(claim)
            session.commit()
            analyze_and_persist_claim(session, claim_id)
            finding = session.scalar(
                select(FraudFinding).where(
                    FraudFinding.claim_id == claim_id,
                    FraudFinding.fraud_flag == "total_mismatch",
                )
            )
            assert finding is not None
            finding_id = finding.id

        detail = client.get(f"/api/claims/{claim_id}")
        assert detail.status_code == 200
        assert detail.json()["fraud_findings"][0]["fraud_flag"] == "total_mismatch"
        assert detail.json()["fraud_findings"][0]["document_references"][0]["page_number"] == 1

        reviewed = client.post(
            f"/api/claims/{claim_id}/fraud-findings/{finding_id}/review",
            json={"outcome": "escalated", "review_note": "Please verify invoice"},
        )
        assert reviewed.status_code == 200
        assert reviewed.json()["review_status"] == "reviewed"
        assert reviewed.json()["officer_outcome"] == "escalated"
        assert reviewed.json()["review_note"] == "Please verify invoice"


def test_challenge_status_includes_detected_fraud_flags(
    client_factory, make_pdf, monkeypatch
) -> None:
    from backend.app.api.routes import adjudication as adjudication_route

    monkeypatch.setattr(adjudication_route, "validate_remote_url", lambda _url: None)
    monkeypatch.setattr(
        hook_processing,
        "download_remote_file",
        lambda *_args, **_kwargs: remote_files.RemoteFile(
            "medical-bill.pdf",
            make_pdf(
                "Medical Bill\n"
                "Room charge  100.00\n"
                "Medicines  200.00\n"
                "Total Billed: 350.00"
            ),
        ),
    )
    client, _settings = client_factory(evaluation_api_enabled=True)

    with client:
        accepted = client.post(
            "/api/eval/claims",
            json={
                "claim_id": "FRAUD-001",
                "policy_number": "POL001",
                "files": ["https://example.com/medical-bill.pdf"],
                "network": True,
            },
        )
        assert accepted.status_code == 200
        status = client.get(accepted.json()["status_url"])

    assert status.status_code == 200
    assert status.json()["status"] == "ready"
    assert status.json()["result"]["fraud_flags"] == ["total_mismatch"]


def test_all_fraud_signals_through_challenge_hook(
    client_factory, make_pdf, monkeypatch
) -> None:
    from backend.app.api.routes import adjudication as adjudication_route

    monkeypatch.setattr(adjudication_route, "validate_remote_url", lambda _url: None)
    documents = {
        "https://acceptance.example/duplicate-a.pdf": (
            "duplicate-a.pdf",
            "Medical Bill\nPatient Name: Taylor Test\nPatient Age: 44\n"
            "Hospital Name: Synthetic Hospital\nBill No: ACCEPT-INV-44A\n"
            "Bill Date: 15/01/2026\nRoom charge  100.00\nMedicines  200.00\n"
            "Total Billed: 300.00",
        ),
        "https://acceptance.example/duplicate-b.pdf": (
            "duplicate-b.pdf",
            "Medical Bill\nPatient Name: Taylor Test\nPatient Age: 44\n"
            "Hospital Name: Synthetic Hospital\nBill No: ACCEPT-INV-44A\n"
            "Bill Date: 16/01/2026\nRoom charge  110.00\nMedicines  200.00\n"
            "Total Billed: 310.00",
        ),
        "https://acceptance.example/impossible-dates.pdf": (
            "impossible-dates.pdf",
            "Discharge Summary\nPatient Name: Date Test\n"
            "Admission Date: 02/04/2026\nDischarge Date: 01/04/2026\n"
            "Diagnosis: Synthetic test",
        ),
        "https://acceptance.example/total-mismatch.pdf": (
            "total-mismatch.pdf",
            "Medical Bill\nPatient Name: Amount Test\n"
            "Room charge  1200.00\nMedicines  300.00\nTotal Billed: 1700.00",
        ),
        "https://acceptance.example/name-age-id.pdf": (
            "name-age-id.pdf",
            "Member ID\nPatient Name: Priya Synthetic\nPatient Age: 36",
        ),
        "https://acceptance.example/name-age-discharge.pdf": (
            "name-age-discharge.pdf",
            "Discharge Summary\nPatient Name: Meera Synthetic\nPatient Age: 49",
        ),
        "https://acceptance.example/clean.pdf": (
            "clean.pdf",
            "Medical Bill\nPatient Name: Clean Synthetic\nBill No: CLEAN-009\n"
            "Lab charges  909.00\nSupplies  91.00\nTotal Billed: 1000.00",
        ),
    }
    pdfs = {
        url: remote_files.RemoteFile(filename, make_pdf(text))
        for url, (filename, text) in documents.items()
    }
    monkeypatch.setattr(
        hook_processing,
        "download_remote_file",
        lambda url, **_kwargs: pdfs[url],
    )
    client, settings = client_factory(evaluation_api_enabled=True)

    def evaluate(claim_id: str, url: str) -> tuple[dict, dict]:
        accepted = client.post(
            "/api/eval/claims",
            json={
                "claim_id": claim_id,
                "policy_number": "POL-ACCEPTANCE",
                "files": [url],
                "network": True,
            },
        )
        assert accepted.status_code == 200
        status = client.get(accepted.json()["status_url"])
        assert status.status_code == 200
        status_payload = status.json()
        assert status_payload["status"] == "ready"
        assert status_payload["result"]["decision"] != "reject"
        with get_session_factory(settings.database_url)() as session:
            submission = session.scalar(
                select(EvaluationSubmission).where(
                    EvaluationSubmission.claim_id == claim_id
                )
            )
            assert submission is not None
            ingestion_claim_id = submission.ingestion_claim_id
        detail_response = client.get(f"/api/claims/{ingestion_claim_id}")
        assert detail_response.status_code == 200
        return status_payload, detail_response.json()

    with client:
        duplicate_a_result, duplicate_a_claim = evaluate(
            "ACC-DUPLICATE-A",
            "https://acceptance.example/duplicate-a.pdf",
        )
        assert duplicate_a_result["result"]["fraud_flags"] == []
        duplicate_b_result, duplicate_b_claim = evaluate(
            "ACC-DUPLICATE-B",
            "https://acceptance.example/duplicate-b.pdf",
        )
        impossible_result, impossible_claim = evaluate(
            "ACC-IMPOSSIBLE-DATES",
            "https://acceptance.example/impossible-dates.pdf",
        )
        total_result, total_claim = evaluate(
            "ACC-TOTAL-MISMATCH",
            "https://acceptance.example/total-mismatch.pdf",
        )
        identity_pair = client.post(
            "/api/eval/claims",
            json={
                "claim_id": "ACC-NAME-AGE-PAIR",
                "policy_number": "POL-ACCEPTANCE",
                "files": [
                    "https://acceptance.example/name-age-id.pdf",
                    "https://acceptance.example/name-age-discharge.pdf",
                ],
                "network": True,
            },
        )
        assert identity_pair.status_code == 200
        identity_pair_status = client.get(identity_pair.json()["status_url"]).json()
        assert identity_pair_status["status"] == "ready"
        with get_session_factory(settings.database_url)() as session:
            identity_submission = session.scalar(
                select(EvaluationSubmission).where(
                    EvaluationSubmission.claim_id == "ACC-NAME-AGE-PAIR"
                )
            )
            assert identity_submission is not None
            identity_pair_claim_id = identity_submission.ingestion_claim_id
        identity_pair_claim = client.get(
            f"/api/claims/{identity_pair_claim_id}"
        ).json()
        clean_result, clean_claim = evaluate(
            "ACC-CLEAN",
            "https://acceptance.example/clean.pdf",
        )

        # A later cross-claim match must also be visible in the first claim's
        # officer workbench, even though its completed evaluation result is a snapshot.
        duplicate_a_fresh = client.get(
            f"/api/claims/{duplicate_a_claim['claim_id']}"
        ).json()

    expectations = (
        (duplicate_b_result, duplicate_b_claim, "duplicate_bill"),
        (impossible_result, impossible_claim, "impossible_dates"),
        (total_result, total_claim, "total_mismatch"),
        (identity_pair_status, identity_pair_claim, "name_age_mismatch"),
        (clean_result, clean_claim, None),
    )
    for result, claim, expected_flag in expectations:
        expected = [expected_flag] if expected_flag else []
        assert result["result"]["fraud_flags"] == expected
        assert [item["fraud_flag"] for item in claim["fraud_findings"]] == expected
        assert result["result"]["decision"] == clean_result["result"]["decision"]
        if expected_flag:
            finding = claim["fraud_findings"][0]
            assert finding["document_references"]
            assert all(
                evidence["page_number"] == 1
                and evidence["document_id"]
                for evidence in finding["document_references"]
            )

    assert clean_result["result"]["decision"] == "query"
    assert [item["fraud_flag"] for item in duplicate_a_fresh["fraud_findings"]] == [
        "duplicate_bill"
    ]
    assert duplicate_a_result["result"]["decision"] == clean_result["result"]["decision"]

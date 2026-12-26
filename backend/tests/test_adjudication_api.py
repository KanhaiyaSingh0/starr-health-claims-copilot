"""Tests for claim adjudication and the gated evaluation hook."""

def _complete_senior_case() -> dict:
    return {
        "policy_plan": "senior",
        "admission_date": "2027-01-01",
        "discharge_date": "2027-01-03",
        "discharge_summary_text": "Ordinary inpatient admission",
        "diagnosis": "acute infection",
        "line_items": [
            {
                "description": "Pharmacy",
                "category": "pharmacy",
                "amount": "50000.00",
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


def test_evaluation_api_is_disabled_by_default(client) -> None:
    response = client.post("/api/eval/claims", json=_complete_senior_case())

    assert response.status_code == 404


def test_evaluation_api_returns_auditable_result_and_get_status(client_factory) -> None:
    test_client, _settings = client_factory(evaluation_api_enabled=True)
    with test_client:
        created_response = test_client.post(
            "/api/eval/claims",
            json=_complete_senior_case(),
        )
        assert created_response.status_code == 200
        created = created_response.json()

        assert created["result"]["claim_type"] == "inpatient"
        assert created["result"]["policy_version"] == "2027"
        assert created["result"]["decision"] == "partial"
        assert created["result"]["age_copay_percent"] == "20"
        assert created["result"]["network_copay_percent"] == "15"
        assert created["result"]["applied_copay_percent"] == "30"
        assert created["result"]["payable_amount"] == "35000.00"
        assert any(
            reference["clause"] == "M7.B"
            for reference in created["result"]["clause_references"]
        )

        fetched_response = test_client.get(created["status_url"])
        assert fetched_response.status_code == 200
        fetched = fetched_response.json()
        assert fetched["run_id"] == created["run_id"]
        assert fetched["input_snapshot"]["network_status"] is False
        assert fetched["result"]["payable_amount"] == "35000.00"


def test_evaluation_api_missing_inputs_returns_query(client_factory) -> None:
    test_client, _settings = client_factory(evaluation_api_enabled=True)
    with test_client:
        response = test_client.post(
            "/api/eval/claims",
            json={
                "admission_date": "2026-12-31",
                "discharge_date": "2026-12-31",
                "gross_amount": "50000",
            },
        )

    assert response.status_code == 200
    result = response.json()["result"]
    assert result["claim_type"] == "daycare"
    assert result["policy_version"] == "pre_2027"
    assert result["decision"] == "query"
    assert result["payable_amount"] is None
    assert "policy_plan" in result["review_reasons"]


def test_claim_adjudication_uses_stored_extraction_and_records_run(
    client, make_pdf
) -> None:
    upload = client.post(
        "/api/claims",
        files=[
            (
                "files",
                (
                    "discharge.pdf",
                    make_pdf(
                        "Discharge Summary\n"
                        "Patient Name: Synthetic Person\n"
                        "Admission Date: 01/01/2027\n"
                        "Discharge Date: 03/01/2027\n"
                        "Diagnosis: infection"
                    ),
                    "application/pdf",
                ),
            )
        ],
    )
    assert upload.status_code == 202
    claim_id = upload.json()["claim_id"]
    response = client.post(
        f"/api/claims/{claim_id}/adjudicate",
        json={
            **_complete_senior_case(),
            "admission_date": None,
            "discharge_date": None,
            "discharge_summary_text": None,
            "diagnosis": None,
        },
    )

    assert response.status_code == 200
    assert response.json()["result"]["claim_type"] == "inpatient"
    assert response.json()["result"]["payable_amount"] == "35000.00"
    stored = client.get(response.json()["status_url"])
    assert stored.status_code == 200
    assert stored.json()["input_snapshot"]["diagnosis"] == "infection"


def test_evaluation_hook_keeps_network_unknown_as_query(client_factory) -> None:
    test_client, _settings = client_factory(evaluation_api_enabled=True)
    request = _complete_senior_case()
    request["network_status"] = None
    with test_client:
        response = test_client.post("/api/eval/claims", json=request)

    result = response.json()["result"]
    assert result["decision"] == "query"
    assert result["payable_amount"] is None
    assert "network_status for 2027 non-network co-pay" in result["review_reasons"]

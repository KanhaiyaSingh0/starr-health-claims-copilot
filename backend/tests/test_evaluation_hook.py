"""Challenge-contract, queueing, download, and SSRF tests."""

from decimal import Decimal
import socket
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

from backend.app.api.routes import adjudication as adjudication_route
from backend.app.db.models import EvaluationSubmission
from backend.app.db.session import get_session_factory
from backend.app.modules.adjudication.calculators.copay import (
    combined_copay,
    copay_amount,
)
from backend.app.modules.adjudication.models import Plan
from backend.app.modules.adjudication.policy_rules import PLAN_RULES
from backend.app.modules.evaluation_hook import processing as hook_processing
from backend.app.modules.evaluation_hook import remote_files


def _challenge_request(
    *,
    claim_id: str = "CLM001",
    files: list[str] | None = None,
    network: bool = True,
) -> dict:
    return {
        "claim_id": claim_id,
        "policy_number": "POL001",
        "files": files or ["https://example.com/claim.pdf"],
        "network": network,
    }


def _allow_test_hosts(monkeypatch) -> None:
    monkeypatch.setattr(adjudication_route, "validate_remote_url", lambda _url: None)


@pytest.mark.parametrize("network", [True, False])
def test_exact_challenge_request_is_accepted_and_status_is_pollable(
    client_factory, monkeypatch, network
) -> None:
    _allow_test_hosts(monkeypatch)
    monkeypatch.setattr(
        adjudication_route,
        "process_evaluation_submission",
        lambda *_args: None,
    )
    client, _settings = client_factory(
        authenticated=False,
        evaluation_api_enabled=True,
    )

    with client:
        created = client.post(
            "/api/eval/claims",
            json=_challenge_request(network=network),
        )
        assert created.status_code == 200
        accepted = created.json()
        assert accepted["status"] == "queued"
        status_url = urlsplit(accepted["status_url"])
        assert status_url.path == "/api/eval/claims/CLM001"
        assert parse_qs(status_url.query).get("status_key")
        assert client.get(status_url.path).status_code == 404
        assert client.get(f"{status_url.path}?status_key=%C3%A9").status_code == 404

        polled = client.get(accepted["status_url"])
        assert polled.status_code == 200
        status = polled.json()
        assert status["status"] == "queued"
        assert status["input_snapshot"]["network"] is network
        assert status["result"]["decision"] == "query"
        assert status["result"]["payable_amount"] == 0
        assert status["result"]["fraud_flags"] == []
        assert status["result"]["claim_type"] == "unknown"
        assert set(status["result"]["fields"]) == {
            "patient_name",
            "admission_date",
            "discharge_date",
            "diagnosis",
            "total_billed",
        }
        assert all(value is None for value in status["result"]["fields"].values())
        assert {
            "run_id",
            "status_url",
            "created_at",
            "input_snapshot",
            "status",
            "result",
        }.issubset(status)


def test_status_endpoint_reports_each_persisted_processing_state(
    client_factory, monkeypatch
) -> None:
    _allow_test_hosts(monkeypatch)
    monkeypatch.setattr(
        adjudication_route,
        "process_evaluation_submission",
        lambda *_args: None,
    )
    client, settings = client_factory(evaluation_api_enabled=True)

    with client:
        response = client.post(
            "/api/eval/claims",
            json=_challenge_request(),
        )
        assert response.status_code == 200
        for state in ("queued", "processing", "ready", "failed"):
            with get_session_factory(settings.database_url)() as session:
                submission = session.scalar(
                    select(EvaluationSubmission).where(
                        EvaluationSubmission.claim_id == "CLM001"
                    )
                )
                assert submission is not None
                submission.status = state
                session.commit()

            polled = client.get(response.json()["status_url"])
            assert polled.json()["status"] == state


def test_identical_duplicate_submission_reuses_existing_job(
    client_factory, monkeypatch
) -> None:
    _allow_test_hosts(monkeypatch)
    scheduled: list[str] = []
    monkeypatch.setattr(
        adjudication_route,
        "process_evaluation_submission",
        lambda submission_id, _settings: scheduled.append(submission_id),
    )
    client, _settings = client_factory(evaluation_api_enabled=True)
    payload = _challenge_request()

    with client:
        first = client.post("/api/eval/claims", json=payload).json()
        second = client.post("/api/eval/claims", json=payload).json()
        changed = client.post(
            "/api/eval/claims",
            json={**payload, "network": False},
        )

    assert first["run_id"] == second["run_id"]
    assert first["status_url"] == second["status_url"]
    assert len(scheduled) == 1
    assert changed.status_code == 409


@pytest.mark.parametrize(
    ("summary", "admission", "discharge", "expected_type", "expected_version"),
    [
        ("Day-care procedure", "01/01/2027", "02/01/2027", "daycare", "2027"),
        ("Ordinary inpatient", "01/01/2027", "02/01/2027", "inpatient", "2027"),
        ("Ordinary inpatient", "31/12/2026", "02/01/2027", "inpatient", "pre_2027"),
    ],
)
@pytest.mark.parametrize("network", [True, False])
def test_multiple_remote_files_are_ingested_and_adjudicated_from_hook_facts(
    client_factory,
    make_pdf,
    monkeypatch,
    summary,
    admission,
    discharge,
    expected_type,
    expected_version,
    network,
) -> None:
    _allow_test_hosts(monkeypatch)
    first_url = "https://example.com/discharge.pdf"
    second_url = "https://example.com/id.pdf"
    downloads = {
        first_url: remote_files.RemoteFile(
            "discharge.pdf",
            make_pdf(
                "Discharge Summary\n"
                "Patient Name: Challenge Patient\n"
                f"Admission Date: {admission}\n"
                f"Discharge Date: {discharge}\n"
                f"Diagnosis: {summary}\n{summary}"
            ),
        ),
        second_url: remote_files.RemoteFile("id.pdf", make_pdf("Member identity card")),
    }
    downloaded_urls: list[str] = []
    seen_network_values: list[bool | None] = []
    real_adjudicate = hook_processing.adjudicate

    def mock_download(url: str, **_kwargs):
        downloaded_urls.append(url)
        return downloads[url]

    def capture_network(engine_input):
        seen_network_values.append(engine_input.network_status)
        return real_adjudicate(engine_input)

    monkeypatch.setattr(hook_processing, "download_remote_file", mock_download)
    monkeypatch.setattr(hook_processing, "adjudicate", capture_network)
    client, _settings = client_factory(evaluation_api_enabled=True)
    payload = _challenge_request(
        files=[first_url, second_url],
        network=network,
    )

    with client:
        created = client.post("/api/eval/claims", json=payload)
        assert created.status_code == 200
        accepted = created.json()
        status = client.get(accepted["status_url"]).json()

    result = status["result"]
    assert status["status"] == "ready"
    assert downloaded_urls == payload["files"]
    assert seen_network_values[-1] is network
    assert result["claim_type"] == expected_type
    assert result["policy_version"] == expected_version
    assert result["decision"] == "query"
    assert result["payable_amount"] == 0
    assert result["fields"]["patient_name"] == "Challenge Patient"
    assert result["fields"]["diagnosis"] == summary
    assert result["fields"]["total_billed"] is None
    assert result["fraud_flags"] == []


def test_missing_document_information_is_null_and_reviewable(
    client_factory, make_pdf, monkeypatch
) -> None:
    _allow_test_hosts(monkeypatch)
    monkeypatch.setattr(
        hook_processing,
        "download_remote_file",
        lambda *_args, **_kwargs: remote_files.RemoteFile(
            "unknown.pdf", make_pdf("Unlabeled document text")
        ),
    )
    client, _settings = client_factory(evaluation_api_enabled=True)

    with client:
        accepted = client.post(
            "/api/eval/claims",
            json=_challenge_request(),
        ).json()
        status = client.get(accepted["status_url"]).json()

    assert status["status"] == "ready"
    assert status["result"]["decision"] == "query"
    assert status["result"]["claim_type"] == "unknown"
    assert all(
        value is None for value in status["result"]["fields"].values()
    )


def test_remote_download_failure_transitions_to_failed(
    client_factory, monkeypatch
) -> None:
    _allow_test_hosts(monkeypatch)

    def fail_download(*_args, **_kwargs):
        raise remote_files.RemoteFileError("mock download failure")

    monkeypatch.setattr(hook_processing, "download_remote_file", fail_download)
    client, _settings = client_factory(evaluation_api_enabled=True)

    with client:
        accepted = client.post(
            "/api/eval/claims",
            json=_challenge_request(),
        ).json()
        status = client.get(accepted["status_url"]).json()

    assert status["status"] == "failed"
    assert status["error_message"] == "RemoteFileError: evaluation failed"


def test_private_and_metadata_destinations_are_rejected(monkeypatch) -> None:
    for url in (
        "http://localhost/claim.pdf",
        "http://127.0.0.1/claim.pdf",
        "http://169.254.169.254/latest/meta-data/",
        "https://user:pass@example.com/claim.pdf",
    ):
        with pytest.raises(remote_files.RemoteFileError):
            remote_files.validate_remote_url(url)

    monkeypatch.setattr(
        remote_files.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("10.0.0.5", 443))
        ],
    )
    with pytest.raises(remote_files.RemoteFileError, match="Private"):
        remote_files._public_targets("https://private.example/claim.pdf")


def test_host_resolution_obeys_download_timeout(monkeypatch) -> None:
    def slow_resolution(*_args, **_kwargs):
        time.sleep(0.1)
        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))
        ]

    monkeypatch.setattr(remote_files.socket, "getaddrinfo", slow_resolution)

    with pytest.raises(remote_files.RemoteFileError, match="resolution timed out"):
        remote_files._public_targets(
            "https://slow.example/claim.pdf",
            timeout_seconds=0.001,
        )


def test_remote_response_size_limit_is_enforced(monkeypatch) -> None:
    class FakeSocket:
        def settimeout(self, _timeout):
            pass

    class FakeResponse:
        status = 200

        def getheader(self, _name):
            return None

        def read(self, size):
            return b"x" * size

    class FakeConnection:
        def __init__(self, *_args, **_kwargs):
            self.sock = FakeSocket()

        def request(self, *_args, **_kwargs):
            pass

        def getresponse(self):
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(remote_files, "_public_targets", lambda _url, **_kwargs: (
        "example.com",
        80,
        [(socket.AF_INET, ("93.184.216.34", 80))],
    ))
    monkeypatch.setattr(remote_files, "_PinnedHTTPConnection", FakeConnection)

    with pytest.raises(remote_files.RemoteFileError, match="size limit"):
        remote_files.download_remote_file(
            "http://example.com/claim.pdf",
            max_bytes=8,
            timeout_seconds=5,
        )


def test_remote_redirects_are_rejected(monkeypatch) -> None:
    class FakeResponse:
        status = 302

    class FakeConnection:
        sock = None

        def __init__(self, *_args, **_kwargs):
            pass

        def request(self, *_args, **_kwargs):
            pass

        def getresponse(self):
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(remote_files, "_public_targets", lambda _url, **_kwargs: (
        "example.com",
        80,
        [(socket.AF_INET, ("93.184.216.34", 80))],
    ))
    monkeypatch.setattr(remote_files, "_PinnedHTTPConnection", FakeConnection)

    with pytest.raises(remote_files.RemoteFileError, match="redirects"):
        remote_files.download_remote_file(
            "http://example.com/claim.pdf",
            max_bytes=1024,
            timeout_seconds=5,
        )


def test_remote_response_timeout_is_enforced(monkeypatch) -> None:
    class FakeResponse:
        status = 200

        def getheader(self, _name):
            return None

    class FakeConnection:
        def __init__(self, *_args, **_kwargs):
            self.sock = None

        def request(self, *_args, **_kwargs):
            pass

        def getresponse(self):
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(remote_files, "_public_targets", lambda _url, **_kwargs: (
        "example.com",
        80,
        [(socket.AF_INET, ("93.184.216.34", 80))],
    ))
    monkeypatch.setattr(remote_files, "_PinnedHTTPConnection", FakeConnection)
    times = iter([10, 12])
    monkeypatch.setattr(remote_files.time, "monotonic", lambda: next(times))

    with pytest.raises(remote_files.RemoteFileError, match="timed out"):
        remote_files.download_remote_file(
            "http://example.com/claim.pdf",
            max_bytes=1024,
            timeout_seconds=1,
        )


@pytest.mark.parametrize(
    ("plan", "age", "network", "version", "expected_rate", "expected_payable"),
    [
        (Plan.SENIOR, 70, False, True, Decimal("30"), Decimal("35000.00")),
        (Plan.SMART, 61, False, True, Decimal("25"), Decimal("37500.00")),
        (Plan.SENIOR, 70, True, True, Decimal("20"), Decimal("40000.00")),
        (Plan.SENIOR, 70, False, False, Decimal("20"), Decimal("40000.00")),
    ],
)
def test_m7_copay_math_from_policy_inputs(
    plan, age, network, version, expected_rate, expected_payable
) -> None:
    plan_copay = (
        PLAN_RULES[plan].smart_age_copay_percent
        if plan is Plan.SMART and age >= 61
        else PLAN_RULES[plan].fixed_copay_percent
    )
    network_rate, applied_rate = combined_copay(
        plan_copay,
        network,
        apply_m7_network_rule=version,
    )
    assert network_rate == (Decimal("15") if version and not network else Decimal("0"))
    assert applied_rate == expected_rate
    assert Decimal("50000") - copay_amount(Decimal("50000"), applied_rate) == expected_payable


def test_smart_age_61_non_network_copay_is_25_percent_with_decimal_rounding() -> None:
    age_rate, combined_rate = combined_copay(Decimal("10"), False, True)
    assert age_rate == Decimal("15")
    assert combined_rate == Decimal("25")
    assert copay_amount(Decimal("0.05"), combined_rate) == Decimal("0.01")

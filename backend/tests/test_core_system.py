"""SOAP contract, session, retry, and officer-submission tests."""

from decimal import Decimal
from datetime import datetime, timezone
import logging
import xml.etree.ElementTree as ET
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import Session

from backend.app.db.models import AdjudicationRun, Claim, CoreDecisionSubmission
from backend.app.db.session import get_session_factory
from backend.app.modules.core_system.service import recover_interrupted_submissions
from backend.app.modules.core_system.soap_client import (
    CORE_NAMESPACE,
    SOAP_NAMESPACE,
    CoreClaimStatus,
    CoreDecisionAcknowledgement,
    CoreSoapClient,
    SoapFaultError,
    SoapProtocolError,
    SoapTimeoutError,
)


def _soap_response(operation: str, fields: dict[str, str], status: int = 200) -> httpx.Response:
    envelope = ET.Element(f"{{{SOAP_NAMESPACE}}}Envelope")
    body = ET.SubElement(envelope, f"{{{SOAP_NAMESPACE}}}Body")
    response = ET.SubElement(body, f"{{{CORE_NAMESPACE}}}{operation}Response")
    for name, value in fields.items():
        ET.SubElement(response, f"{{{CORE_NAMESPACE}}}{name}").text = value
    return httpx.Response(
        status,
        content=ET.tostring(envelope, encoding="utf-8"),
        headers={"Content-Type": "text/xml; charset=utf-8"},
    )


def _soap_fault(code: str, status: int = 500) -> httpx.Response:
    envelope = ET.Element(f"{{{SOAP_NAMESPACE}}}Envelope")
    body = ET.SubElement(envelope, f"{{{SOAP_NAMESPACE}}}Body")
    fault = ET.SubElement(body, f"{{{SOAP_NAMESPACE}}}Fault")
    ET.SubElement(fault, "faultcode").text = "soapenv:Client"
    ET.SubElement(fault, "faultstring").text = f"synthetic fault {code}"
    detail = ET.SubElement(fault, "detail")
    ET.SubElement(detail, f"{{{CORE_NAMESPACE}}}ErrorCode").text = code
    return httpx.Response(
        status,
        content=ET.tostring(envelope, encoding="utf-8"),
        headers={"Content-Type": "text/xml; charset=utf-8"},
    )


def _client(
    handler,
    *,
    clock=lambda: 100.0,
    sleep=lambda _seconds: None,
    max_retries: int = 3,
) -> CoreSoapClient:
    return CoreSoapClient(
        endpoint_url="https://core.test/core",
        username="synthetic-user",
        password="synthetic-password",
        timeout_seconds=2,
        max_retries=max_retries,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        clock=clock,
        sleep=sleep,
    )


def _operation(request: httpx.Request) -> tuple[str, dict[str, str]]:
    root = ET.fromstring(request.content)
    body = next(item for item in root if item.tag.endswith("Body"))
    operation = body[0]
    return (
        operation.tag.rsplit("}", 1)[-1],
        {
            child.tag.rsplit("}", 1)[-1]: child.text or ""
            for child in operation
        },
    )


def test_login_get_policy_and_session_reuse() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        operation, fields = _operation(request)
        calls.append(operation)
        assert request.headers["SOAPAction"] == f'"{CORE_NAMESPACE}/{operation}"'
        if operation == "Login":
            assert fields == {
                "Username": "synthetic-user",
                "Password": "synthetic-password",
            }
            return _soap_response(
                operation,
                {"SessionToken": "synthetic-token", "ExpiresInSeconds": "300"},
            )
        assert fields["SessionToken"] == "synthetic-token"
        return _soap_response(
            operation,
            {
                "Policy": "",
                "PolicyNumber": "SYNTH-POL",
                "Plan": "Senior",
                "MemberName": "Synthetic Member",
                "Age": "67",
                "Gender": "X",
                "DateOfBirth": "1959-01-01",
                "SumInsured": "500000.00",
                "FirstPolicyStartDate": "2020-01-01",
            },
        )

    client = _client(handler)
    policy = client.get_policy("SYNTH-POL")
    client.close()

    assert policy.policy_number == "SYNTH-POL"
    assert policy.plan == "Senior"
    assert policy.age == 67
    assert policy.sum_insured == Decimal("500000.00")
    assert calls == ["Login", "GetPolicy"]


def test_decision_submission_uses_documented_fields_and_request_id() -> None:
    observed: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        operation, fields = _operation(request)
        if operation == "Login":
            return _soap_response(
                operation,
                {"SessionToken": "token", "ExpiresInSeconds": "300"},
            )
        observed.update(fields)
        return _soap_response(
            operation,
            {"ReferenceNumber": "CORE-123", "Status": "SUBMITTED"},
        )

    client = _client(handler)
    acknowledgement = client.submit_claim_decision(
        claim_id="SYNTHETIC-CLAIM",
        decision="approve",
        payable_amount=Decimal("123.45"),
        remarks="Synthetic SOAP test",
        request_id="synthetic-request-id",
    )
    client.close()

    assert acknowledgement == CoreDecisionAcknowledgement("CORE-123", "SUBMITTED")
    assert observed == {
        "SessionToken": "token",
        "ClaimId": "SYNTHETIC-CLAIM",
        "Decision": "APPROVE",
        "PayableAmount": "123.45",
        "Remarks": "Synthetic SOAP test",
        "RequestId": "synthetic-request-id",
    }


def test_soap_logs_do_not_include_claim_data_tokens_or_credentials(caplog) -> None:
    caplog.set_level(logging.INFO, logger="backend.app.modules.core_system.soap_client")

    def handler(request: httpx.Request) -> httpx.Response:
        operation, _fields = _operation(request)
        if operation == "Login":
            return _soap_response(
                operation,
                {"SessionToken": "sensitive-session-token", "ExpiresInSeconds": "300"},
            )
        return _soap_response(
            operation,
            {"ReferenceNumber": "CORE-LOG-TEST", "Status": "SUBMITTED"},
        )

    client = _client(handler)
    client.submit_claim_decision(
        claim_id="SYNTHETIC-PRIVATE-CLAIM-ID",
        decision="approve",
        payable_amount=Decimal("9876.54"),
        remarks="Synthetic private remark",
        request_id="synthetic-correlation-id",
    )
    client.close()

    logs = caplog.text
    assert any(
        getattr(record, "correlation_id", None) == "synthetic-correlation-id"
        for record in caplog.records
    )
    assert "SYNTHETIC-PRIVATE-CLAIM-ID" not in logs
    assert "9876.54" not in logs
    assert "Synthetic private remark" not in logs
    assert "sensitive-session-token" not in logs
    assert "synthetic-password" not in logs


def test_expired_session_refreshes_and_replays_same_idempotent_request() -> None:
    login_count = 0
    submit_request_ids: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal login_count
        operation, fields = _operation(request)
        if operation == "Login":
            login_count += 1
            return _soap_response(
                operation,
                {"SessionToken": f"token-{login_count}", "ExpiresInSeconds": "300"},
            )
        submit_request_ids.append(fields["RequestId"])
        if len(submit_request_ids) == 1:
            return _soap_fault("SESSION_EXPIRED")
        assert fields["SessionToken"] == "token-2"
        return _soap_response(
            operation,
            {"ReferenceNumber": "CORE-REFRESH", "Status": "SUBMITTED"},
        )

    client = _client(handler)
    result = client.submit_claim_decision(
        claim_id="SYNTHETIC-CLAIM",
        decision="partial",
        payable_amount=Decimal("50"),
        remarks="synthetic",
        request_id="same-idempotency-key",
    )
    client.close()

    assert result.reference_number == "CORE-REFRESH"
    assert login_count == 2
    assert submit_request_ids == ["same-idempotency-key"] * 2


def test_session_refreshes_at_server_expiry_and_twenty_five_call_limit() -> None:
    now = [100.0]
    login_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal login_count
        operation, fields = _operation(request)
        if operation == "Login":
            login_count += 1
            return _soap_response(
                operation,
                {"SessionToken": f"token-{login_count}", "ExpiresInSeconds": "300"},
            )
        return _soap_response(
            operation,
            {"Status": "PENDING", "ReferenceNumber": "", "PayableAmount": ""},
        )

    client = _client(handler, clock=lambda: now[0])
    for _ in range(25):
        client.get_claim_status("SYNTHETIC-CLAIM")
    now[0] += 301
    response = client.get_claim_status("SYNTHETIC-CLAIM")
    client.close()

    assert response == CoreClaimStatus("PENDING", None, None)
    assert login_count == 2


def test_call_limit_causes_session_refresh_before_expiry() -> None:
    login_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal login_count
        operation, _fields = _operation(request)
        if operation == "Login":
            login_count += 1
            return _soap_response(
                operation,
                {"SessionToken": f"token-{login_count}", "ExpiresInSeconds": "300"},
            )
        return _soap_response(
            operation,
            {"Status": "PENDING", "ReferenceNumber": "", "PayableAmount": ""},
        )

    client = _client(handler)
    for _ in range(26):
        client.get_claim_status("SYNTHETIC-CLAIM")
    client.close()

    assert login_count == 2


def test_system_busy_is_retried_with_bounded_exponential_backoff() -> None:
    submit_count = 0
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal submit_count
        operation, _fields = _operation(request)
        if operation == "Login":
            return _soap_response(
                operation,
                {"SessionToken": "token", "ExpiresInSeconds": "300"},
            )
        submit_count += 1
        if submit_count < 3:
            return _soap_fault("SYSTEM_BUSY")
        return _soap_response(
            operation,
            {"ReferenceNumber": "CORE-BUSY-RETRY", "Status": "SUBMITTED"},
        )

    client = _client(handler, sleep=delays.append)
    result = client.submit_claim_decision(
        claim_id="SYNTHETIC-CLAIM",
        decision="approve",
        payable_amount=Decimal("1.00"),
        remarks="synthetic",
        request_id="fixed-request-id",
    )
    client.close()

    assert result.status == "SUBMITTED"
    assert submit_count == 3
    assert delays == [0.25, 0.5]


def test_policy_not_found_fault_is_parsed_and_sanitized() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        operation, _fields = _operation(request)
        if operation == "Login":
            return _soap_response(
                operation,
                {"SessionToken": "token", "ExpiresInSeconds": "300"},
            )
        return _soap_fault("POLICY_NOT_FOUND")

    client = _client(handler)
    with pytest.raises(SoapFaultError) as exc_info:
        client.get_policy("SYNTH-NOT-FOUND")
    client.close()

    assert exc_info.value.code == "POLICY_NOT_FOUND"
    assert "synthetic fault" not in str(exc_info.value)


def test_timeout_and_invalid_soap_responses_are_explicit() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        operation, _fields = _operation(request)
        if operation == "Login":
            return _soap_response(
                operation,
                {"SessionToken": "token", "ExpiresInSeconds": "300"},
            )
        raise httpx.ReadTimeout("synthetic timeout", request=request)

    timeout_client = _client(timeout_handler)
    with pytest.raises(SoapTimeoutError):
        timeout_client.submit_claim_decision(
            claim_id="SYNTHETIC-CLAIM",
            decision="approve",
            payable_amount=Decimal("1.00"),
            remarks="synthetic",
            request_id="timeout-request",
        )
    timeout_client.close()

    invalid_client = _client(
        lambda _request: httpx.Response(200, content=b"<not-soap")
    )
    with pytest.raises(SoapProtocolError):
        invalid_client.get_policy("SYNTH-POL")
    invalid_client.close()

    incomplete_client = _client(
        lambda request: (
            _soap_response(
                "Login",
                {"SessionToken": "token", "ExpiresInSeconds": "300"},
            )
            if _operation(request)[0] == "Login"
            else _soap_response("SubmitClaimDecision", {"Status": "SUBMITTED"})
        )
    )
    with pytest.raises(SoapProtocolError):
        incomplete_client.submit_claim_decision(
            claim_id="SYNTHETIC-CLAIM",
            decision="approve",
            payable_amount=Decimal("1.00"),
            remarks="synthetic",
            request_id="missing-reference-id",
        )
    incomplete_client.close()


class FakeCoreClient:
    def __init__(self) -> None:
        self.submit_calls: list[dict[str, object]] = []
        self.status = CoreClaimStatus("PENDING", None, None)
        self.submit_error: Exception | None = None

    def submit_claim_decision(self, **kwargs) -> CoreDecisionAcknowledgement:
        self.submit_calls.append(kwargs)
        if self.submit_error is not None:
            error = self.submit_error
            self.submit_error = None
            raise error
        return CoreDecisionAcknowledgement("CORE-SYNTH-1", "SUBMITTED")

    def get_claim_status(self, _claim_id: str) -> CoreClaimStatus:
        return self.status


def _seed_claim_and_run(
    settings,
    *,
    claim_id: str = "synthetic-claim",
) -> str:
    session: Session = get_session_factory(settings.database_url)()
    run_id = str(uuid4())
    session.add(Claim(id=claim_id, status="ready"))
    session.add(
        AdjudicationRun(
            id=run_id,
            claim_id=claim_id,
            endpoint="claim_adjudication",
            input_snapshot={},
            result={
                "decision": "partial",
                "payable_amount": "75.00",
                "claim_type": "inpatient",
                "policy_version": "2027",
                "policy_plan": "family",
                "gross_amount": "100.00",
                "calculations": [],
                "amount_after_deductions": "75.00",
                "age_copay_percent": "0",
                "network_copay_percent": "0",
                "applied_copay_percent": "0",
                "copay_amount": "0.00",
                "reason": "Synthetic recommendation",
                "review_reasons": [],
                "clause_references": [],
                "fields": {},
                "fraud_flags": [],
            },
        )
    )
    session.commit()
    session.close()
    return run_id


def _officer_request(run_id: str) -> dict[str, object]:
    return {
        "adjudication_run_id": run_id,
        "decision": "approve",
        "payable_amount": "80.25",
        "officer_confirmed": True,
        "policy_number": "SYNTH-POLICY",
        "remarks": "Synthetic officer-approved decision",
    }


def test_officer_approval_is_separate_and_duplicate_posts_are_idempotent(
    client_factory,
) -> None:
    client, settings = client_factory()
    core = FakeCoreClient()
    with client:
        client.app.state.core_soap_client = core
        run_id = _seed_claim_and_run(settings)
        initial = client.get(
            "/api/claims/synthetic-claim/core-submissions/latest"
        ).json()
        assert initial["status"] == "not_submitted"

        response = client.post(
            "/api/claims/synthetic-claim/core-submissions",
            json=_officer_request(run_id),
        )
        assert response.status_code == 202
        assert response.json()["status"] == "pending"
        submitted = client.get(
            "/api/claims/synthetic-claim/core-submissions/latest"
        ).json()
        assert submitted["status"] == "submitted_successfully"
        assert submitted["ai_recommendation"]["decision"] == "partial"
        assert submitted["officer_decision"] == "approve"
        assert submitted["officer_payable_amount"] == "80.25"
        assert submitted["core_reference_number"] == "CORE-SYNTH-1"
        assert len(core.submit_calls) == 1

        duplicate_response = client.post(
            "/api/claims/synthetic-claim/core-submissions",
            json=_officer_request(run_id),
        )
        assert duplicate_response.status_code == 202
        duplicate = duplicate_response.json()
        assert duplicate["submission_id"] == submitted["submission_id"]
        assert duplicate["request_id"] == submitted["request_id"]
        assert len(core.submit_calls) == 1
        assert "policy_number" not in core.submit_calls[0]

        changed_decision = _officer_request(run_id)
        changed_decision["payable_amount"] = "80.26"
        conflict = client.post(
            "/api/claims/synthetic-claim/core-submissions",
            json=changed_decision,
        )
        assert conflict.status_code == 409
        assert len(core.submit_calls) == 1


def test_officer_confirmation_is_required_and_ai_run_must_belong_to_claim(
    client_factory,
) -> None:
    client, settings = client_factory()
    with client:
        client.app.state.core_soap_client = FakeCoreClient()
        run_id = _seed_claim_and_run(settings)
        unconfirmed = _officer_request(run_id)
        unconfirmed["officer_confirmed"] = False
        assert (
            client.post(
                "/api/claims/synthetic-claim/core-submissions",
                json=unconfirmed,
            ).status_code
            == 422
        )
        mismatched_run = _officer_request(str(uuid4()))
        assert (
            client.post(
                "/api/claims/synthetic-claim/core-submissions",
                json=mismatched_run,
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/claims/synthetic-claim/core-submissions/latest"
            ).json()["status"]
            == "not_submitted"
        )


def test_uncertain_result_is_reconciled_then_retried_with_same_request_id(
    client_factory,
) -> None:
    client, settings = client_factory()
    core = FakeCoreClient()
    core.submit_error = SoapTimeoutError("timeout")
    with client:
        client.app.state.core_soap_client = core
        run_id = _seed_claim_and_run(settings)
        first_response = client.post(
            "/api/claims/synthetic-claim/core-submissions",
            json=_officer_request(run_id),
        )
        assert first_response.json()["status"] == "pending"
        first = client.get(
            "/api/claims/synthetic-claim/core-submissions/latest"
        ).json()
        assert first["status"] == "reconciliation_required"
        assert first["core_status"] == "PENDING"
        assert first["core_reference_number"] is None
        request_id = first["request_id"]
        assert first["attempt_count"] == 2

        retry_response = client.post(
            f"/api/core-submissions/{first['submission_id']}/retry"
        )
        assert retry_response.json()["status"] == "pending"
        retried = client.get(
            "/api/claims/synthetic-claim/core-submissions/latest"
        ).json()
        assert retried["status"] == "submitted_successfully"
        assert len(core.submit_calls) == 2
        assert [call["request_id"] for call in core.submit_calls] == [
            request_id,
            request_id,
        ]
        assert retried["request_id"] == request_id


def test_core_fault_persists_sanitized_failure_and_allows_explicit_retry(
    client_factory,
) -> None:
    client, settings = client_factory()
    core = FakeCoreClient()
    core.submit_error = SoapFaultError("SYSTEM_BUSY")
    with client:
        client.app.state.core_soap_client = core
        run_id = _seed_claim_and_run(settings)
        failed_response = client.post(
            "/api/claims/synthetic-claim/core-submissions",
            json=_officer_request(run_id),
        )
        assert failed_response.json()["status"] == "pending"
        failed = client.get(
            "/api/claims/synthetic-claim/core-submissions/latest"
        ).json()
        assert failed["status"] == "submission_failed"
        assert "temporarily busy" in failed["sanitized_error"]

        retry_response = client.post(
            f"/api/core-submissions/{failed['submission_id']}/retry"
        )
        assert retry_response.json()["status"] == "pending"
        retried = client.get(
            "/api/claims/synthetic-claim/core-submissions/latest"
        ).json()
        assert retried["status"] == "submitted_successfully"
        assert len(core.submit_calls) == 2
        assert (
            core.submit_calls[0]["request_id"]
            == core.submit_calls[1]["request_id"]
        )


def test_nonretryable_fault_does_not_offer_or_accept_retry(client_factory) -> None:
    client, settings = client_factory()
    core = FakeCoreClient()
    core.submit_error = SoapFaultError("INVALID_REQUEST")
    with client:
        client.app.state.core_soap_client = core
        run_id = _seed_claim_and_run(settings)
        client.post(
            "/api/claims/synthetic-claim/core-submissions",
            json=_officer_request(run_id),
        )
        failed = client.get(
            "/api/claims/synthetic-claim/core-submissions/latest"
        ).json()
        assert failed["status"] == "submission_failed"
        assert failed["retry_eligible"] is False
        retry = client.post(
            f"/api/core-submissions/{failed['submission_id']}/retry"
        )
        assert retry.status_code == 409
        assert len(core.submit_calls) == 1


def test_reconcile_endpoint_preserves_uncertain_state_and_core_snapshot(
    client_factory,
) -> None:
    client, settings = client_factory()
    core = FakeCoreClient()
    core.submit_error = SoapTimeoutError("synthetic timeout")
    with client:
        client.app.state.core_soap_client = core
        run_id = _seed_claim_and_run(settings)
        pending_response = client.post(
            "/api/claims/synthetic-claim/core-submissions",
            json=_officer_request(run_id),
        )
        pending = client.get(
            "/api/claims/synthetic-claim/core-submissions/latest"
        ).json()
        core.status = CoreClaimStatus(
            "SUBMITTED",
            "CORE-REF-RECON",
            Decimal("80.25"),
        )

        reconcile_response = client.post(
            f"/api/core-submissions/{pending['submission_id']}/reconcile"
        )
        assert reconcile_response.json()["status"] == "pending"
        reconciled = client.get(
            "/api/claims/synthetic-claim/core-submissions/latest"
        ).json()

        assert reconciled["status"] == "reconciliation_required"
        assert reconciled["core_reference_number"] == "CORE-REF-RECON"
        assert reconciled["core_response"]["PayableAmount"] == "80.25"


def test_application_restart_marks_inflight_core_submission_uncertain(
    client_factory,
) -> None:
    client, settings = client_factory()
    with client:
        run_id = _seed_claim_and_run(settings)
        session = get_session_factory(settings.database_url)()
        submission = CoreDecisionSubmission(
            claim_id="synthetic-claim",
            adjudication_run_id=run_id,
            submission_digest="a" * 64,
            request_id=str(uuid4()),
            officer_decision="approve",
            officer_payable_amount=Decimal("75.00"),
            officer_confirmed_at=datetime.now(timezone.utc),
            status="pending",
        )
        session.add(submission)
        session.commit()

        assert recover_interrupted_submissions(session) == 1
        session.refresh(submission)
        assert submission.status == "reconciliation_required"
        assert submission.core_response == {
            "reconciliation": "application_restart"
        }
        session.close()

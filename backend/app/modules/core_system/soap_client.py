"""SOAP 1.1 client for the documented Starr Health Core sandbox contract."""

import logging
import re
import threading
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Callable, Mapping
from urllib.parse import urlsplit
from uuid import uuid4
import xml.etree.ElementTree as ET

import httpx

logger = logging.getLogger(__name__)

SOAP_NAMESPACE = "http://schemas.xmlsoap.org/soap/envelope/"
CORE_NAMESPACE = "http://starrhealth.example/core/v1"
SESSION_LIFETIME_SECONDS = 300
SESSION_CALL_LIMIT = 25
_SAFE_FAULT_MESSAGES = {
    "SESSION_EXPIRED": "Core session expired.",
    "POLICY_NOT_FOUND": "Core could not find the requested policy.",
    "INVALID_REQUEST": "Core rejected the request as invalid.",
    "SYSTEM_BUSY": "Core is temporarily busy.",
}
_FAULT_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


class CoreSoapError(Exception):
    """Base error without raw SOAP payload or credentials."""


class CoreConfigurationError(CoreSoapError):
    pass


class SoapFaultError(CoreSoapError):
    def __init__(self, code: str) -> None:
        self.code = code
        self.safe_message = _SAFE_FAULT_MESSAGES.get(
            code, f"Core returned SOAP fault ({code})."
        )
        super().__init__(self.safe_message)


class SoapTimeoutError(CoreSoapError):
    pass


class SoapTransportError(CoreSoapError):
    pass


class SoapProtocolError(CoreSoapError):
    pass


@dataclass(frozen=True)
class CorePolicy:
    policy_number: str
    plan: str
    member_name: str
    age: int
    gender: str
    date_of_birth: str
    sum_insured: Decimal
    first_policy_start_date: str


@dataclass(frozen=True)
class CoreDecisionAcknowledgement:
    reference_number: str
    status: str


@dataclass(frozen=True)
class CoreClaimStatus:
    status: str
    reference_number: str | None
    payable_amount: Decimal | None


class CoreSoapClient:
    """Thread-safe token manager and SOAP operation client."""

    def __init__(
        self,
        *,
        endpoint_url: str,
        username: str,
        password: str,
        timeout_seconds: float = 20,
        max_retries: int = 3,
        http_client: httpx.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._endpoint_url = endpoint_url
        self._username = username
        self._password = password
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._clock = clock
        self._sleep = sleep
        self._http = http_client or httpx.Client(
            timeout=timeout_seconds,
            follow_redirects=False,
        )
        self._lock = threading.RLock()
        self._session_token: str | None = None
        self._session_expires_at = 0.0
        self._session_calls = 0

    def close(self) -> None:
        self._http.close()

    def _validate_configuration(self) -> None:
        parsed = urlsplit(self._endpoint_url)
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or not parsed.path
            or not self._username.strip()
            or not self._password
        ):
            raise CoreConfigurationError(
                "SOAP endpoint, username, and password must be configured with HTTPS."
            )

    @staticmethod
    def _local_name(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    def _send(
        self,
        operation: str,
        fields: Mapping[str, str],
        correlation_id: str,
    ) -> dict[str, str]:
        self._validate_configuration()
        envelope = ET.Element(f"{{{SOAP_NAMESPACE}}}Envelope")
        ET.SubElement(envelope, f"{{{SOAP_NAMESPACE}}}Header")
        body = ET.SubElement(envelope, f"{{{SOAP_NAMESPACE}}}Body")
        operation_element = ET.SubElement(
            body, f"{{{CORE_NAMESPACE}}}{operation}"
        )
        for name, value in fields.items():
            ET.SubElement(operation_element, f"{{{CORE_NAMESPACE}}}{name}").text = value

        try:
            response = self._http.post(
                self._endpoint_url,
                content=ET.tostring(envelope, encoding="utf-8"),
                headers={
                    "Content-Type": "text/xml; charset=utf-8",
                    "SOAPAction": f'"{CORE_NAMESPACE}/{operation}"',
                },
                timeout=self._timeout_seconds,
            )
        except httpx.TimeoutException as error:
            logger.warning(
                "core_soap_operation_timeout",
                extra={
                    "correlation_id": correlation_id,
                    "operation": operation,
                    "outcome": "timeout",
                },
            )
            raise SoapTimeoutError("Core SOAP request timed out.") from error
        except httpx.RequestError as error:
            logger.warning(
                "core_soap_transport_failed",
                extra={
                    "correlation_id": correlation_id,
                    "operation": operation,
                    "outcome": "transport_error",
                },
            )
            raise SoapTransportError("Core SOAP transport failed.") from error

        try:
            root = ET.fromstring(response.content)
        except ET.ParseError as error:
            logger.warning(
                "core_soap_invalid_xml",
                extra={
                    "correlation_id": correlation_id,
                    "operation": operation,
                    "outcome": "invalid_response",
                },
            )
            raise SoapProtocolError("Core returned an invalid SOAP response.") from error

        if self._local_name(root.tag) != "Envelope":
            raise SoapProtocolError("Core response is not a SOAP envelope.")
        body_element = next(
            (element for element in root if self._local_name(element.tag) == "Body"),
            None,
        )
        if body_element is None or len(body_element) == 0:
            raise SoapProtocolError("Core SOAP response has no body.")
        response_element = body_element[0]
        if self._local_name(response_element.tag) == "Fault":
            fault_code = next(
                (
                    element.text.strip()
                    for element in response_element.iter()
                    if self._local_name(element.tag) == "ErrorCode"
                    and element.text
                ),
                None,
            )
            if fault_code is None:
                fault_string = next(
                    (
                        element.text.strip()
                        for element in response_element.iter()
                        if self._local_name(element.tag) == "faultstring"
                        and element.text
                    ),
                    "",
                )
                fault_code = (
                    fault_string.upper()
                    if fault_string.upper() in _SAFE_FAULT_MESSAGES
                    else "SOAP_FAULT"
                )
            elif not _FAULT_CODE_PATTERN.fullmatch(fault_code):
                fault_code = "SOAP_FAULT"
            logger.warning(
                "core_soap_fault",
                extra={
                    "correlation_id": correlation_id,
                    "operation": operation,
                    "fault_code": fault_code,
                    "outcome": "fault",
                },
            )
            raise SoapFaultError(fault_code)
        if response.status_code >= 400:
            logger.warning(
                "core_soap_http_error",
                extra={
                    "correlation_id": correlation_id,
                    "operation": operation,
                    "http_status": response.status_code,
                    "outcome": "http_error",
                },
            )
            raise SoapTransportError(
                f"Core SOAP endpoint returned HTTP {response.status_code}."
            )
        expected_name = f"{operation}Response"
        if self._local_name(response_element.tag) != expected_name:
            raise SoapProtocolError(
                f"Core SOAP response did not contain {expected_name}."
            )

        result = {
            self._local_name(element.tag): (element.text or "").strip()
            for element in response_element.iter()
            if element is not response_element and len(element) == 0
        }
        logger.info(
            "core_soap_response_parsed",
            extra={
                "correlation_id": correlation_id,
                "operation": operation,
                "outcome": "response_parsed",
            },
        )
        return result

    @staticmethod
    def _log_operation_completed(operation: str, correlation_id: str) -> None:
        logger.info(
            "core_soap_operation_completed",
            extra={
                "correlation_id": correlation_id,
                "operation": operation,
                "outcome": "success",
            },
        )

    def _clear_session(self) -> None:
        self._session_token = None
        self._session_expires_at = 0.0
        self._session_calls = 0

    def _login(self) -> None:
        correlation_id = str(uuid4())
        for attempt in range(1, self._max_retries + 1):
            try:
                response = self._send(
                    "Login",
                    {"Username": self._username, "Password": self._password},
                    correlation_id,
                )
            except SoapFaultError as error:
                if error.code != "SYSTEM_BUSY" or attempt == self._max_retries:
                    raise
                self._sleep(min(0.25 * (2 ** (attempt - 1)), 2.0))
                continue

            token = response.get("SessionToken")
            if not token:
                raise SoapProtocolError("Core login response omitted SessionToken.")
            expires = response.get("ExpiresInSeconds")
            try:
                lifetime = int(expires) if expires else SESSION_LIFETIME_SECONDS
            except ValueError as error:
                raise SoapProtocolError(
                    "Core login response contained an invalid session expiry."
                ) from error
            if lifetime <= 0:
                raise SoapProtocolError(
                    "Core login response contained an invalid session expiry."
                )
            self._session_token = token
            self._session_expires_at = self._clock() + min(
                lifetime, SESSION_LIFETIME_SECONDS
            )
            self._session_calls = 0
            self._log_operation_completed("Login", correlation_id)
            return
        raise SoapProtocolError("Core login did not complete.")

    def _ensure_session(self) -> str:
        if (
            self._session_token is None
            or self._clock() >= self._session_expires_at
            or self._session_calls >= SESSION_CALL_LIMIT
        ):
            self._clear_session()
            self._login()
        if self._session_token is None:
            raise SoapProtocolError("Core session was not established.")
        return self._session_token

    def _authenticated_call(
        self,
        operation: str,
        fields: Mapping[str, str],
        correlation_id: str,
    ) -> dict[str, str]:
        busy_attempt = 0
        refreshed_session = False
        while True:
            token = self._ensure_session()
            self._session_calls += 1
            request_fields = {"SessionToken": token, **fields}
            try:
                return self._send(operation, request_fields, correlation_id)
            except SoapFaultError as error:
                if error.code == "SESSION_EXPIRED" and not refreshed_session:
                    self._clear_session()
                    refreshed_session = True
                    continue
                if error.code == "SYSTEM_BUSY" and busy_attempt < self._max_retries - 1:
                    self._sleep(min(0.25 * (2 ** busy_attempt), 2.0))
                    busy_attempt += 1
                    continue
                raise

    def get_policy(self, policy_number: str) -> CorePolicy:
        if not policy_number.strip():
            raise ValueError("Policy number is required.")
        correlation_id = str(uuid4())
        with self._lock:
            values = self._authenticated_call(
                "GetPolicy",
                {"PolicyNumber": policy_number.strip()},
                correlation_id,
            )
        required = (
            "PolicyNumber",
            "Plan",
            "MemberName",
            "Age",
            "Gender",
            "DateOfBirth",
            "SumInsured",
            "FirstPolicyStartDate",
        )
        if any(not values.get(field) for field in required):
            raise SoapProtocolError("Core policy response omitted required fields.")
        try:
            age = int(values["Age"])
            sum_insured = Decimal(values["SumInsured"])
        except (ValueError, InvalidOperation) as error:
            raise SoapProtocolError("Core policy response contained invalid fields.") from error
        if age < 0 or not sum_insured.is_finite() or sum_insured < 0:
            raise SoapProtocolError("Core policy response contained invalid fields.")
        self._log_operation_completed("GetPolicy", correlation_id)
        return CorePolicy(
            policy_number=values["PolicyNumber"],
            plan=values["Plan"],
            member_name=values["MemberName"],
            age=age,
            gender=values["Gender"],
            date_of_birth=values["DateOfBirth"],
            sum_insured=sum_insured,
            first_policy_start_date=values["FirstPolicyStartDate"],
        )

    def submit_claim_decision(
        self,
        *,
        claim_id: str,
        decision: str,
        payable_amount: Decimal,
        remarks: str,
        request_id: str,
    ) -> CoreDecisionAcknowledgement:
        normalized_decision = decision.upper()
        if normalized_decision not in {"APPROVE", "PARTIAL", "REJECT", "QUERY"}:
            raise ValueError("Decision is not supported by the core SOAP contract.")
        if not payable_amount.is_finite() or payable_amount < 0:
            raise ValueError("Payable amount must be a finite non-negative amount.")
        try:
            amount = payable_amount.quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        except InvalidOperation as error:
            raise ValueError("Payable amount cannot be represented in paise.") from error
        correlation_id = request_id
        with self._lock:
            values = self._authenticated_call(
                "SubmitClaimDecision",
                {
                    "ClaimId": claim_id,
                    "Decision": normalized_decision,
                    "PayableAmount": format(amount, ".2f"),
                    "Remarks": remarks,
                    "RequestId": request_id,
                },
                correlation_id,
            )
        reference_number = values.get("ReferenceNumber")
        status = values.get("Status")
        if not reference_number or not status:
            raise SoapProtocolError(
                "Core decision response omitted ReferenceNumber or Status."
            )
        self._log_operation_completed("SubmitClaimDecision", correlation_id)
        return CoreDecisionAcknowledgement(reference_number, status)

    def get_claim_status(self, claim_id: str) -> CoreClaimStatus:
        if not claim_id.strip():
            raise ValueError("Claim identifier is required.")
        correlation_id = str(uuid4())
        with self._lock:
            values = self._authenticated_call(
                "GetClaimStatus",
                {"ClaimId": claim_id},
                correlation_id,
            )
        status = values.get("Status")
        if not status:
            raise SoapProtocolError("Core claim status response omitted Status.")
        amount_text = values.get("PayableAmount")
        try:
            amount = Decimal(amount_text) if amount_text else None
        except InvalidOperation as error:
            raise SoapProtocolError(
                "Core claim status response contained an invalid payable amount."
            ) from error
        if amount is not None and (not amount.is_finite() or amount < 0):
            raise SoapProtocolError(
                "Core claim status response contained an invalid payable amount."
            )
        self._log_operation_completed("GetClaimStatus", correlation_id)
        return CoreClaimStatus(
            status=status,
            reference_number=values.get("ReferenceNumber") or None,
            payable_amount=amount,
        )

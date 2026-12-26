"""Pure fraud-signal analysis over persisted claim and document evidence."""

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from difflib import SequenceMatcher
from typing import Any

from backend.app.db.models import Claim, Document, ExtractionResult
from backend.app.modules.extraction.completeness import (
    has_complete_line_item_extraction,
)

_CENT = Decimal("0.01")
_TOTAL_TOLERANCE = Decimal("0.01")
_FLAG_NAMES = {
    "duplicate_bill",
    "impossible_dates",
    "total_mismatch",
    "name_age_mismatch",
}


@dataclass(frozen=True)
class FindingDraft:
    claim_id: str
    fraud_flag: str
    severity: str
    explanation: str
    document_references: list[dict[str, Any]]
    extracted_values: dict[str, Any]
    confidence: float


def _field_values(document: Document, field_name: str) -> list[ExtractionResult]:
    return [
        result
        for result in document.extractions
        if result.field_name == field_name and result.value is not None
    ]


def _ref(
    claim_id: str,
    document: Document,
    result: ExtractionResult | None = None,
) -> dict[str, Any]:
    page_number = result.source_page if result is not None else (
        document.pages[0].page_number if document.pages else None
    )
    return {
        "claim_id": claim_id,
        "document_id": document.id,
        "page_number": page_number,
        "field_name": result.field_name if result is not None else None,
    }


def _unique_values(
    documents: list[Document], field_name: str
) -> list[tuple[Document, ExtractionResult]]:
    records: list[tuple[Document, ExtractionResult]] = []
    for document in documents:
        records.extend((document, result) for result in _field_values(document, field_name))
    return records


def _decimal(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return amount if amount.is_finite() else None


def _rounded(amount: Decimal) -> Decimal:
    return amount.quantize(_CENT, rounding=ROUND_HALF_UP)


def _normalized_identifier(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).casefold())


def _is_bill_document(document: Document) -> bool:
    return document.classification == "bill" or any(
        _field_values(document, field_name)
        for field_name in ("bill_number", "total_billed", "line_items")
    )


def _normalized_name(value: Any) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(value).casefold()))


def _names_conflict(left: str, right: str) -> bool:
    left_norm = _normalized_name(left)
    right_norm = _normalized_name(right)
    if not left_norm or not right_norm or left_norm == right_norm:
        return False
    if SequenceMatcher(None, left_norm, right_norm).ratio() >= 0.78:
        return False

    left_tokens = left_norm.split()
    right_tokens = right_norm.split()
    if set(left_tokens) == set(right_tokens):
        return False
    if len(left_tokens) == len(right_tokens):
        aligned = all(
            a == b
            or (len(a) == 1 and b.startswith(a))
            or (len(b) == 1 and a.startswith(b))
            or SequenceMatcher(None, a, b).ratio() >= 0.78
            for a, b in zip(left_tokens, right_tokens)
        )
        if aligned:
            return False
        if set(left_tokens).intersection(right_tokens):
            return True
    return SequenceMatcher(None, left_norm, right_norm).ratio() < 0.62


def _date_value(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _unique_date_records(
    documents: list[Document], field_name: str
) -> list[tuple[Document, ExtractionResult, date]]:
    records = []
    for document, result in _unique_values(documents, field_name):
        parsed = _date_value(result.value)
        if parsed:
            records.append((document, result, parsed))
    return records


def _date_findings(claim: Claim, documents: list[Document]) -> list[FindingDraft]:
    findings: list[FindingDraft] = []
    admissions = _unique_date_records(documents, "admission_date")
    discharges = _unique_date_records(documents, "discharge_date")

    for admission_doc, admission_result, admission in admissions:
        for discharge_doc, discharge_result, discharge in discharges:
            if discharge < admission:
                findings.append(
                    FindingDraft(
                        claim_id=claim.id,
                        fraud_flag="impossible_dates",
                        severity="high",
                        explanation=(
                            "Recorded discharge date is earlier than the recorded "
                            "admission date."
                        ),
                        document_references=[
                            _ref(claim.id, admission_doc, admission_result),
                            _ref(claim.id, discharge_doc, discharge_result),
                        ],
                        extracted_values={
                            "admission_date": admission.isoformat(),
                            "discharge_date": discharge.isoformat(),
                        },
                        confidence=min(
                            admission_result.confidence, discharge_result.confidence
                        ),
                    )
                )

    if admissions and discharges:
        earliest_admission = min(item[2] for item in admissions)
        latest_discharge = max(item[2] for item in discharges)
        if latest_discharge >= earliest_admission:
            for field_name in ("bill_date", "treatment_date"):
                for document, result, value in _unique_date_records(
                    documents, field_name
                ):
                    if value < earliest_admission or value > latest_discharge:
                        findings.append(
                            FindingDraft(
                                claim_id=claim.id,
                                fraud_flag="impossible_dates",
                                severity="low",
                                explanation=(
                                    f"Recorded {field_name.replace('_', ' ')} falls "
                                    "outside the documented admission-to-discharge period."
                                ),
                                document_references=[
                                    _ref(claim.id, document, result),
                                    *[
                                        _ref(claim.id, source, source_result)
                                        for source, source_result, _ in admissions[:1]
                                    ],
                                    *[
                                        _ref(claim.id, source, source_result)
                                        for source, source_result, _ in discharges[:1]
                                    ],
                                ],
                                extracted_values={
                                    "admission_date": earliest_admission.isoformat(),
                                    "discharge_date": latest_discharge.isoformat(),
                                    field_name: value.isoformat(),
                                },
                                confidence=min(
                                    result.confidence,
                                    admissions[0][1].confidence,
                                    discharges[0][1].confidence,
                                ),
                            )
                        )

    for admission_doc, admission_result, admission in admissions:
        for dob_doc, dob_result, dob in _unique_date_records(documents, "patient_dob"):
            if dob > admission:
                findings.append(
                    FindingDraft(
                        claim_id=claim.id,
                        fraud_flag="impossible_dates",
                        severity="medium",
                        explanation=(
                            "Recorded patient date of birth is after the documented "
                            "admission date."
                        ),
                        document_references=[
                            _ref(claim.id, dob_doc, dob_result),
                            _ref(claim.id, admission_doc, admission_result),
                        ],
                        extracted_values={
                            "patient_dob": dob.isoformat(),
                            "admission_date": admission.isoformat(),
                        },
                        confidence=min(dob_result.confidence, admission_result.confidence),
                    )
                )

    for field_name in ("admission_date", "discharge_date"):
        records = _unique_date_records(documents, field_name)
        distinct = {record[2] for record in records}
        if len(distinct) > 1:
            findings.append(
                FindingDraft(
                    claim_id=claim.id,
                    fraud_flag="impossible_dates",
                    severity="low",
                    explanation=(
                        f"Claim documents contain conflicting {field_name.replace('_', ' ')} "
                        "values; officer verification is required."
                    ),
                    document_references=[
                        _ref(claim.id, document, result)
                        for document, result, _ in records
                    ],
                    extracted_values={
                        field_name: sorted(value.isoformat() for value in distinct)
                    },
                    confidence=min(result.confidence for _, result, _ in records),
                )
            )
    return findings


def _total_findings(claim: Claim, documents: list[Document]) -> list[FindingDraft]:
    if any(document.status != "ready" for document in documents):
        return []
    totals = _unique_values(documents, "total_billed")
    if len(totals) != 1:
        return []
    distinct_totals = {_decimal(result.value) for _, result in totals}
    distinct_totals.discard(None)
    if len(distinct_totals) != 1:
        return []

    line_records = _unique_values(documents, "line_items")
    bill_documents = [
        document
        for document in documents
        if document.classification == "bill"
        or _field_values(document, "line_items")
    ]
    if not line_records or not bill_documents:
        return []
    complete = True
    for document in bill_documents:
        document_lines = _field_values(document, "line_items")
        text = "\n".join(page.text for page in document.pages)
        if not document_lines or not has_complete_line_item_extraction(
            text, len(document_lines)
        ):
            complete = False
            break
    if not complete:
        return []

    extracted_total = next(iter(distinct_totals))
    line_sum = Decimal("0")
    for _, result in line_records:
        value = result.value
        amount = _decimal(value.get("amount")) if isinstance(value, dict) else None
        if amount is None:
            return []
        line_sum += amount
    expected_total = _rounded(line_sum)
    reported_total = _rounded(extracted_total)
    difference = _rounded(reported_total - expected_total)
    if abs(difference) <= _TOTAL_TOLERANCE:
        return []

    supporting = [
        _ref(claim.id, document, result)
        for document, result in totals
    ] + [
        _ref(claim.id, document, result)
        for document, result in line_records
    ]
    confidence = min(
        result.confidence for _, result in [*totals, *line_records]
    )
    return [
        FindingDraft(
            claim_id=claim.id,
            fraud_flag="total_mismatch",
            severity="medium",
            explanation=(
                "The extracted bill total differs from the sum of completely "
                "extracted line items by more than ₹0.01."
            ),
            document_references=supporting,
            extracted_values={
                "expected_total": str(expected_total),
                "extracted_total": str(reported_total),
                "difference": str(difference),
                "tolerance": str(_TOTAL_TOLERANCE),
            },
            confidence=confidence,
        )
    ]


def _name_age_findings(claim: Claim, documents: list[Document]) -> list[FindingDraft]:
    findings: list[FindingDraft] = []
    name_records = _unique_values(documents, "patient_name")
    conflicts: list[tuple[Document, ExtractionResult, Document, ExtractionResult]] = []
    for index, (left_doc, left) in enumerate(name_records):
        for right_doc, right in name_records[index + 1 :]:
            if left_doc.id != right_doc.id and _names_conflict(
                str(left.value), str(right.value)
            ):
                conflicts.append((left_doc, left, right_doc, right))

    age_records = _unique_values(documents, "patient_age")
    ages: list[tuple[Document, ExtractionResult, int]] = []
    for document, result in age_records:
        try:
            age = int(result.value)
        except (TypeError, ValueError):
            continue
        if 0 <= age <= 125:
            ages.append((document, result, age))
    age_conflicts = [
        (left_doc, left, left_age, right_doc, right, right_age)
        for index, (left_doc, left, left_age) in enumerate(ages)
        for right_doc, right, right_age in ages[index + 1 :]
        if left_doc.id != right_doc.id and abs(left_age - right_age) >= 3
    ]

    dob_records = _unique_date_records(documents, "patient_dob")
    dob_conflicts = [
        (left_doc, left, left_date, right_doc, right, right_date)
        for index, (left_doc, left, left_date) in enumerate(dob_records)
        for right_doc, right, right_date in dob_records[index + 1 :]
        if left_doc.id != right_doc.id and abs((left_date - right_date).days) > 31
    ]

    if not conflicts and not age_conflicts and not dob_conflicts:
        return findings
    references: list[dict[str, Any]] = []
    values: dict[str, Any] = {}
    confidences: list[float] = []
    if conflicts:
        left_doc, left, right_doc, right = conflicts[0]
        references.extend(
            [
                _ref(claim.id, left_doc, left),
                _ref(claim.id, right_doc, right),
            ]
        )
        values["patient_names"] = [left.value, right.value]
        confidences.extend([left.confidence, right.confidence])
    if age_conflicts:
        left_doc, left, left_age, right_doc, right, right_age = age_conflicts[0]
        references.extend(
            [
                _ref(claim.id, left_doc, left),
                _ref(claim.id, right_doc, right),
            ]
        )
        values["patient_ages"] = [left_age, right_age]
        confidences.extend([left.confidence, right.confidence])
    if dob_conflicts:
        left_doc, left, left_date, right_doc, right, right_date = dob_conflicts[0]
        references.extend(
            [
                _ref(claim.id, left_doc, left),
                _ref(claim.id, right_doc, right),
            ]
        )
        values["patient_dates_of_birth"] = [
            left_date.isoformat(),
            right_date.isoformat(),
        ]
        confidences.extend([left.confidence, right.confidence])
    deduped_refs = list(
        {
            (
                item["claim_id"],
                item["document_id"],
                item["page_number"],
                item["field_name"],
            ): item
            for item in references
        }.values()
    )
    return [
        FindingDraft(
            claim_id=claim.id,
            fraud_flag="name_age_mismatch",
            severity="medium",
            explanation=(
                "Patient name, age, or date-of-birth evidence conflicts across "
                "claim documents. Spelling/OCR variation is tolerated; review "
                "the cited source pages before drawing a conclusion."
            ),
            document_references=deduped_refs,
            extracted_values=values,
            confidence=min(confidences),
        )
    ]


def _duplicate_findings(
    claim: Claim,
    documents: list[Document],
    peer_documents: list[Document],
) -> list[FindingDraft]:
    signals: dict[tuple[str, str], dict[str, Any]] = {}

    def add_signal(
        current: Document,
        peer: Document,
        description: str,
        value_key: str,
        value: Any,
        confidence: float,
        current_result: ExtractionResult | None = None,
        peer_result: ExtractionResult | None = None,
        supporting_results: list[
            tuple[Document, ExtractionResult]
        ] | None = None,
    ) -> None:
        pair = tuple(sorted((current.id, peer.id)))
        entry = signals.setdefault(
            pair,
            {
                "current": current,
                "peer": peer,
                "reasons": set(),
                "values": {},
                "references": [],
                "confidence": 0.0,
            },
        )
        entry["reasons"].add(description)
        entry["values"][value_key] = value
        entry["references"].extend(
            [
                _ref(claim.id, current, current_result),
                _ref(peer.claim_id, peer, peer_result),
            ]
        )
        entry["references"].extend(
            _ref(document.claim_id, document, result)
            for document, result in supporting_results or []
        )
        entry["confidence"] = max(entry["confidence"], confidence)

    for current in documents:
        for peer in peer_documents:
            if peer.claim_id == claim.id:
                continue
            if (
                current.sha256 == peer.sha256
                and _is_bill_document(current)
                and _is_bill_document(peer)
            ):
                add_signal(
                    current,
                    peer,
                    "identical SHA-256 document content",
                    "sha256",
                    current.sha256,
                    1.0,
                )

            current_bills = _field_values(current, "bill_number")
            peer_bills = _field_values(peer, "bill_number")
            for current_bill in current_bills:
                normalized = _normalized_identifier(current_bill.value)
                if not normalized:
                    continue
                for peer_bill in peer_bills:
                    if normalized == _normalized_identifier(peer_bill.value):
                        add_signal(
                            current,
                            peer,
                            "matching normalized bill number across claims",
                            "bill_numbers",
                            [current_bill.value, peer_bill.value],
                            min(current_bill.confidence, peer_bill.confidence),
                            current_bill,
                            peer_bill,
                        )

            current_facts = {
                name: _field_values(current, name)
                for name in ("hospital_name", "bill_date", "total_billed", "patient_name")
            }
            peer_facts = {
                name: _field_values(peer, name)
                for name in ("hospital_name", "bill_date", "total_billed", "patient_name")
            }
            if not all(current_facts.values()) or not all(peer_facts.values()):
                continue
            left_values = {name: str(items[0].value) for name, items in current_facts.items()}
            right_values = {name: str(items[0].value) for name, items in peer_facts.items()}
            totals_equal = _decimal(left_values["total_billed"]) == _decimal(
                right_values["total_billed"]
            )
            if (
                _normalized_name(left_values["hospital_name"])
                == _normalized_name(right_values["hospital_name"])
                and left_values["bill_date"] == right_values["bill_date"]
                and totals_equal
                and not _names_conflict(
                    left_values["patient_name"], right_values["patient_name"]
                )
            ):
                matching_results = [
                    current_facts[name][0] for name in current_facts
                ] + [peer_facts[name][0] for name in peer_facts]
                add_signal(
                    current,
                    peer,
                    "matching hospital, bill date, amount, and patient details",
                    "matching_bill_details",
                    {
                        "current_claim": left_values,
                        "other_claim": right_values,
                    },
                    min(result.confidence for result in matching_results),
                    current_facts["total_billed"][0],
                    peer_facts["total_billed"][0],
                    supporting_results=[
                        (current, current_facts[name][0]) for name in current_facts
                    ]
                    + [(peer, peer_facts[name][0]) for name in peer_facts],
                )

    findings: list[FindingDraft] = []
    for entry in signals.values():
        refs = list(
            {
                (
                    item["claim_id"],
                    item["document_id"],
                    item["page_number"],
                    item["field_name"],
                ): item
                for item in entry["references"]
            }.values()
        )
        reasons = sorted(entry["reasons"])
        explanation = "Possible duplicate bill evidence: " + "; ".join(reasons) + "."
        for target_claim in {claim.id, entry["peer"].claim_id}:
            findings.append(
                FindingDraft(
                    claim_id=target_claim,
                    fraud_flag="duplicate_bill",
                    severity="high" if "identical SHA-256 document content" in reasons else "medium",
                    explanation=explanation,
                    document_references=refs,
                    extracted_values=entry["values"],
                    confidence=entry["confidence"],
                )
            )
    return findings


def analyze_claim(
    claim: Claim, peer_documents: list[Document] | None = None
) -> list[FindingDraft]:
    """Analyze a claim and optional cross-claim evidence without changing decisions."""
    documents = list(claim.documents)
    findings = [
        *_date_findings(claim, documents),
        *_total_findings(claim, documents),
        *_name_age_findings(claim, documents),
        *_duplicate_findings(claim, documents, peer_documents or []),
    ]
    if any(finding.fraud_flag not in _FLAG_NAMES for finding in findings):
        raise ValueError("Fraud analyzer emitted an unsupported flag")
    return findings


def stable_evidence_key(finding: FindingDraft) -> str:
    """Create a stable, content-derived idempotency key for a finding."""
    import hashlib

    content = json.dumps(
        {
            "flag": finding.fraud_flag,
            "references": sorted(
                finding.document_references,
                key=lambda ref: (
                    ref["claim_id"],
                    ref["document_id"],
                    ref["page_number"] or 0,
                    ref["field_name"] or "",
                ),
            ),
            "values": finding.extracted_values,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(content.encode("utf-8")).hexdigest()

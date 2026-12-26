"""Conservative, page-aware extraction of explicitly labeled claim fields."""

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from backend.app.modules.ocr_classification.ocr import PageText

FIELD_NAMES = (
    "patient_name",
    "admission_date",
    "discharge_date",
    "diagnosis",
    "total_billed",
    "line_items",
    "hospital_name",
    "patient_age",
    "patient_dob",
    "bill_number",
    "bill_date",
    "treatment_date",
)


@dataclass(frozen=True)
class ExtractedValue:
    field_name: str
    value: Any
    source_page: int
    confidence: float
    method: str


_DATE_TOKEN = re.compile(
    r"\b(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|"
    r"\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})\b"
)
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%m/%d/%Y",
    "%m-%d-%Y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%d %B %Y",
    "%d %b %Y",
)
_LINE_ITEM = re.compile(
    r"^\s*(?P<description>[A-Za-z][A-Za-z0-9 /&().-]{2,60}?)"
    r"\s{2,}(?:(?P<quantity>\d+(?:\.\d+)?)\s{2,})?"
    r"(?:₹|INR\s*|Rs\.?\s*)?(?P<amount>\d[\d,]*(?:\.\d{1,2})?)\s*$",
    re.IGNORECASE,
)
_NON_ITEM_LABELS = {
    "amount",
    "balance",
    "grand total",
    "net amount",
    "subtotal",
    "tax",
    "total",
    "total amount",
    "total billed",
}


def _labeled_value(text: str, labels: tuple[str, ...]) -> str | None:
    label_pattern = "|".join(labels)
    match = re.search(
        rf"(?im)^\s*(?:{label_pattern})\s*[:\-]\s*([^\r\n|]+)",
        text,
    )
    if match is None:
        return None
    value = re.sub(r"\s+", " ", match.group(1)).strip(" \t:;-")
    return value or None


def _parse_date(value: str) -> str | None:
    match = _DATE_TOKEN.search(value)
    if match is None:
        return None
    token = match.group(0)
    for date_format in _DATE_FORMATS:
        try:
            return datetime.strptime(token, date_format).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_amount(value: str) -> float | None:
    normalized = value.replace(",", "").strip()
    try:
        return float(normalized)
    except ValueError:
        return None


def _make_value(
    page: PageText,
    field_name: str,
    value: Any,
    field_confidence: float,
) -> ExtractedValue:
    return ExtractedValue(
        field_name=field_name,
        value=value,
        source_page=page.page_number,
        confidence=round(min(page.confidence, field_confidence), 4),
        method=f"label_regex:{page.method}",
    )


def extract_fields(pages: list[PageText]) -> list[ExtractedValue]:
    """Return only values explicitly supported by page text."""
    extracted: list[ExtractedValue] = []
    for page in pages:
        text = page.text
        if not text.strip():
            continue

        patient_name = _labeled_value(
            text,
            (r"patient\s+name", r"member\s+name", r"insured\s+name"),
        )
        if patient_name:
            extracted.append(_make_value(page, "patient_name", patient_name, 0.88))

        for field_name, labels in (
            ("admission_date", (r"date\s+of\s+admission", r"admission\s+date", r"admitted\s+on")),
            ("discharge_date", (r"date\s+of\s+discharge", r"discharge\s+date", r"discharged\s+on")),
        ):
            raw_date = _labeled_value(text, labels)
            parsed_date = _parse_date(raw_date) if raw_date else None
            if parsed_date:
                extracted.append(_make_value(page, field_name, parsed_date, 0.9))

        for field_name, labels in (
            (
                "patient_dob",
                (
                    r"date\s+of\s+birth",
                    r"birth\s+date",
                    r"date\s+birth",
                    r"patient\s+dob",
                    r"dob",
                ),
            ),
            (
                "bill_date",
                (r"date\s+of\s+bill", r"bill\s+date", r"invoice\s+date"),
            ),
            (
                "treatment_date",
                (r"date\s+of\s+treatment", r"treatment\s+date", r"service\s+date"),
            ),
        ):
            raw_date = _labeled_value(text, labels)
            parsed_date = _parse_date(raw_date) if raw_date else None
            if parsed_date:
                extracted.append(_make_value(page, field_name, parsed_date, 0.9))

        bill_number = _labeled_value(
            text,
            (
                r"bill\s+(?:number|no\.?|#)",
                r"invoice\s+(?:number|no\.?|#)",
                r"receipt\s+(?:number|no\.?|#)",
            ),
        )
        if bill_number:
            extracted.append(_make_value(page, "bill_number", bill_number[:100], 0.9))

        diagnosis = _labeled_value(text, (r"final\s+diagnosis", r"diagnosis"))
        if diagnosis:
            extracted.append(_make_value(page, "diagnosis", diagnosis[:250], 0.82))

        billed = _labeled_value(
            text,
            (r"total\s+billed", r"total\s+bill", r"bill\s+total", r"total\s+amount", r"net\s+amount"),
        )
        amount = _parse_amount(billed) if billed else None
        if amount is not None:
            extracted.append(_make_value(page, "total_billed", amount, 0.88))

        hospital_name = _labeled_value(
            text,
            (r"hospital\s+name", r"name\s+of\s+hospital"),
        )
        if hospital_name:
            extracted.append(_make_value(page, "hospital_name", hospital_name[:150], 0.86))

        age_text = _labeled_value(text, (r"patient\s+age", r"age"))
        age_match = re.search(r"\b(\d{1,3})\b", age_text or "")
        if age_match:
            age = int(age_match.group(1))
            if 0 <= age <= 125:
                extracted.append(_make_value(page, "patient_age", age, 0.82))

        for line in text.splitlines():
            item_match = _LINE_ITEM.match(line)
            if item_match is None:
                continue
            description = re.sub(r"\s+", " ", item_match.group("description")).strip()
            if description.lower() in _NON_ITEM_LABELS:
                continue
            item_amount = _parse_amount(item_match.group("amount"))
            if item_amount is None:
                continue
            item: dict[str, str | float] = {
                "description": description,
                "amount": item_amount,
            }
            quantity = item_match.group("quantity")
            if quantity:
                item["quantity"] = float(quantity)
            extracted.append(_make_value(page, "line_items", item, 0.68))

    return extracted

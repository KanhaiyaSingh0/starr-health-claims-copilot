"""Conservative completeness checks for extracted bill line items."""

import re

from backend.app.modules.extraction.service import _LINE_ITEM, _NON_ITEM_LABELS

_MONEY_AT_LINE_END = re.compile(
    r"(?:₹|INR\s*|Rs\.?\s*)?\d[\d,]*(?:\.\d{1,2})?\s*$",
    re.IGNORECASE,
)


def has_complete_line_item_extraction(text: str, extracted_count: int) -> bool:
    """Return true only when every amount-like row was parsed as a line item."""
    candidate_count = 0
    for line in text.splitlines():
        if not _MONEY_AT_LINE_END.search(line):
            continue
        description = _MONEY_AT_LINE_END.sub("", line).strip(" \t:-")
        if description.lower() in _NON_ITEM_LABELS or not description:
            continue
        candidate_count += 1
        match = _LINE_ITEM.match(line)
        if match is None or match.group("description").strip().lower() in _NON_ITEM_LABELS:
            return False
    return candidate_count > 0 and candidate_count == extracted_count

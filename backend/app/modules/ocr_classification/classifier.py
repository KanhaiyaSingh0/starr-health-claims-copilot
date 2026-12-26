"""Rule-based document classification using text and filename metadata."""

import re
from dataclasses import dataclass
from typing import Literal

DocumentClass = Literal["bill", "discharge", "prescription", "ID", "other"]


@dataclass(frozen=True)
class Classification:
    document_type: DocumentClass
    confidence: float


_PATTERNS: tuple[tuple[DocumentClass, tuple[str, ...]], ...] = (
    (
        "discharge",
        (r"\bdischarge\s+summary\b", r"\bdate\s+of\s+discharge\b", r"\bdischarged\s+on\b"),
    ),
    (
        "prescription",
        (r"\bprescription\b", r"\brx\b", r"\bdosage\b", r"\btablets?\b", r"\bcapsules?\b"),
    ),
    (
        "ID",
        (r"\baadhaar\b", r"\bmember\s+id\b", r"\bidentity\s+card\b", r"\binsured\s+id\b"),
    ),
    (
        "bill",
        (
            r"\binvoice\b",
            r"\bmedical\s+bill\b",
            r"\bamount\s+due\b",
            r"\btotal\s+billed\b",
            r"\breceipt\b",
            r"\bbill\b",
        ),
    ),
)


def classify_document(
    text: str,
    filename: str = "",
    content_type: str = "",
) -> Classification:
    """Classify from extracted text, falling back to explicit filename hints."""
    normalized_text = text.lower()
    normalized_name = re.sub(r"[_-]+", " ", filename.lower())

    for document_type, patterns in _PATTERNS:
        if any(re.search(pattern, normalized_text) for pattern in patterns):
            return Classification(document_type=document_type, confidence=0.92)

    for document_type, patterns in _PATTERNS:
        if any(re.search(pattern, normalized_name) for pattern in patterns):
            return Classification(document_type=document_type, confidence=0.72)

    if content_type not in {"application/pdf", "image/jpeg", "image/png"}:
        return Classification(document_type="other", confidence=0.2)
    return Classification(document_type="other", confidence=0.35)

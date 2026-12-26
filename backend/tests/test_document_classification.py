"""Document classification tests."""

import pytest

from backend.app.modules.ocr_classification.classifier import classify_document


@pytest.mark.parametrize(
    ("text", "filename", "expected"),
    [
        ("Medical Bill\nTotal Billed: 450.00", "", "bill"),
        ("DISCHARGE SUMMARY\nDiagnosis: fever", "", "discharge"),
        ("Prescription\nDosage: one tablet", "", "prescription"),
        ("Member ID card", "", "ID"),
        ("Unlabeled page", "hospital_bill.pdf", "bill"),
        ("Unlabeled page", "IMG_1204.jpg", "other"),
    ],
)
def test_classifies_using_text_and_filename(text: str, filename: str, expected: str) -> None:
    result = classify_document(text, filename, "application/pdf")

    assert result.document_type == expected
    assert 0.0 <= result.confidence <= 1.0

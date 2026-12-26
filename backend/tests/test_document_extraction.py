"""PDF/OCR extraction and provenance tests."""

from io import BytesIO

import pymupdf
from PIL import Image, ImageDraw

from backend.app.modules.extraction.service import FIELD_NAMES, extract_fields
from backend.app.modules.ocr_classification.ocr import (
    PageText,
    RapidOCREngine,
    extract_document_pages,
)


class UnusedOCR:
    def recognize(self, image_bytes: bytes) -> tuple[str, float]:
        raise AssertionError("Native PDF text should not invoke OCR")


class EmptyOCR:
    def recognize(self, image_bytes: bytes) -> tuple[str, float]:
        return "", 0.0


def test_pdf_text_extraction_uses_native_text(make_pdf, tmp_path) -> None:
    path = tmp_path / "native.pdf"
    path.write_bytes(make_pdf("Patient Name: Synthetic Person\nTotal Billed: 1250.00"))

    pages = extract_document_pages(path, UnusedOCR())
    fields = extract_fields(pages)

    assert pages[0].method == "native_pdf_text"
    assert {field.field_name: field.value for field in fields}["patient_name"] == "Synthetic Person"
    assert {field.field_name: field.value for field in fields}["total_billed"] == 1250.0


def test_missing_fields_are_not_invented() -> None:
    fields = extract_fields([PageText(1, "Unlabeled document text only.", "native_pdf_text", 1.0)])

    assert fields == []
    assert len(FIELD_NAMES) == 12


def test_bill_identity_and_patient_dob_have_page_provenance() -> None:
    fields = extract_fields(
        [
            PageText(
                3,
                "Patient DOB: 02/03/1980\nBill No: INV-123\n"
                "Invoice Date: 15/04/2026\nTreatment Date: 14/04/2026",
                "native_pdf_text",
                1.0,
            )
        ]
    )
    values = {field.field_name: field for field in fields}
    assert values["patient_dob"].value == "1980-03-02"
    assert values["bill_number"].value == "INV-123"
    assert values["bill_date"].value == "2026-04-15"
    assert values["treatment_date"].value == "2026-04-14"
    assert all(values[field].source_page == 3 for field in values)


def test_line_item_is_extracted_only_from_a_structured_row() -> None:
    fields = extract_fields(
        [PageText(1, "Lab Panel     2     350.00", "native_pdf_text", 1.0)]
    )
    line_item = next(field for field in fields if field.field_name == "line_items")

    assert line_item.value == {
        "description": "Lab Panel",
        "amount": 350.0,
        "quantity": 2.0,
    }


def test_page_number_is_preserved_for_extracted_field(make_pdf, tmp_path) -> None:
    path = tmp_path / "two-pages.pdf"
    path.write_bytes(make_pdf("", "Admission Date: 14/02/2026"))

    pages = extract_document_pages(path, EmptyOCR())
    fields = extract_fields(pages)
    admission_date = next(field for field in fields if field.field_name == "admission_date")

    assert admission_date.value == "2026-02-14"
    assert admission_date.source_page == 2
    assert admission_date.method == "label_regex:native_pdf_text"


def test_rapidocr_recognizes_synthetic_image() -> None:
    image = Image.new("RGB", (1000, 180), "white")
    ImageDraw.Draw(image).text((35, 60), "Patient Name: Synthetic Test Patient", fill="black")
    buffer = BytesIO()
    image.save(buffer, format="PNG")

    text, confidence = RapidOCREngine().recognize(buffer.getvalue())

    assert "Synthetic Test Patient" in text
    assert confidence > 0.5


def test_scanned_pdf_page_uses_rapidocr(tmp_path) -> None:
    image = Image.new("RGB", (1000, 180), "white")
    ImageDraw.Draw(image).text((35, 60), "Patient Name: Synthetic Scan Patient", fill="black")
    image_buffer = BytesIO()
    image.save(image_buffer, format="PNG")

    document = pymupdf.open()
    page = document.new_page()
    page.insert_image(page.rect, stream=image_buffer.getvalue())
    pdf_path = tmp_path / "scanned.pdf"
    document.save(pdf_path)
    document.close()

    pages = extract_document_pages(pdf_path, RapidOCREngine())

    assert pages[0].method == "rapidocr_onnxruntime"
    assert "Synthetic Scan Patient" in pages[0].text

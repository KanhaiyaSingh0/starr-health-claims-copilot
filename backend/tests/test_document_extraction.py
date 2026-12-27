"""PDF/OCR extraction and provenance tests."""

from io import BytesIO
from pathlib import Path
import weakref

import pymupdf
import pytest
from PIL import Image, ImageDraw

from backend.app.modules.extraction.service import FIELD_NAMES, extract_fields
from backend.app.modules.ocr_classification import ocr as ocr_module
from backend.app.modules.ocr_classification.ocr import (
    PageText,
    extract_document_pages,
    get_rapid_ocr_engine,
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


def test_shared_rapidocr_engine_reuses_three_single_thread_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import cv2
    import rapidocr_onnxruntime.utils as rapidocr_utils

    # OCR thread limiting relies on this version's SessionOptions factory.
    # Keep this check so deployment cannot silently float to an incompatible API.
    assert callable(rapidocr_utils.SessionOptions)

    monkeypatch.setattr(ocr_module, "_SHARED_ENGINE", None)
    original_inference_session = rapidocr_utils.InferenceSession
    session_options = []

    def count_sessions(*args, **kwargs):
        session_options.append(kwargs["sess_options"])
        return original_inference_session(*args, **kwargs)

    monkeypatch.setattr(rapidocr_utils, "InferenceSession", count_sessions)
    image = Image.new("RGB", (1000, 180), "white")
    ImageDraw.Draw(image).text((35, 60), "Patient Name: Synthetic Test Patient", fill="black")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    image_bytes = buffer.getvalue()

    first_engine = get_rapid_ocr_engine()
    second_engine = get_rapid_ocr_engine()
    text, confidence = first_engine.recognize(image_bytes)
    repeated_text, repeated_confidence = second_engine.recognize(image_bytes)

    assert first_engine is second_engine
    assert "Synthetic Test Patient" in text
    assert confidence > 0.5
    assert repeated_text == text
    assert repeated_confidence == confidence
    assert len(session_options) == 3
    assert all(options.intra_op_num_threads == 1 for options in session_options)
    assert all(options.inter_op_num_threads == 1 for options in session_options)
    assert cv2.getNumThreads() == 1


def test_scanned_pdf_pages_release_pixmaps_and_ocr_sequentially(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakePixmap:
        def tobytes(self, _format: str) -> bytes:
            return b"synthetic-png"

    pixmap_references = []

    class FakePage:
        def get_text(self, _mode: str) -> str:
            return ""

        def get_pixmap(self, **_kwargs) -> FakePixmap:
            if pixmap_references:
                assert pixmap_references[-1]() is None
            pixmap = FakePixmap()
            pixmap_references.append(weakref.ref(pixmap))
            return pixmap

    class FakeDocument:
        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def __iter__(self):
            return iter((FakePage(), FakePage()))

    class SequentialOCR:
        active_calls = 0
        maximum_active_calls = 0
        call_count = 0

        def recognize(self, _image_bytes: bytes) -> tuple[str, float]:
            self.active_calls += 1
            self.maximum_active_calls = max(
                self.maximum_active_calls,
                self.active_calls,
            )
            self.call_count += 1
            self.active_calls -= 1
            return f"page {self.call_count}", 0.9

    monkeypatch.setattr(ocr_module.pymupdf, "open", lambda _path: FakeDocument())
    recognizer = SequentialOCR()

    pages = extract_document_pages(Path("scanned.pdf"), recognizer)

    assert [page.text for page in pages] == ["page 1", "page 2"]
    assert recognizer.call_count == 2
    assert recognizer.maximum_active_calls == 1
    assert all(reference() is None for reference in pixmap_references)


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

    pages = extract_document_pages(pdf_path, get_rapid_ocr_engine())

    assert pages[0].method == "rapidocr_onnxruntime"
    assert "Synthetic Scan Patient" in pages[0].text

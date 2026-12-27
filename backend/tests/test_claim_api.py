"""Claim upload, status, and document API tests."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks
from PIL import Image, ImageDraw

from backend.app.api.routes import claims
from backend.app.db.models import Claim, Document, ProcessingJob
from backend.app.db.session import get_session_factory
from backend.app.modules.document_ingestion.capacity import reserve_processing_slot
from backend.app.modules.document_ingestion import processing


def test_multi_file_upload_and_claim_apis(client, make_pdf) -> None:
    files = [
        ("files", ("invoice.pdf", make_pdf("Medical Bill\nTotal Billed: 780.00"), "application/pdf")),
        (
            "files",
            (
                "summary.pdf",
                make_pdf("Discharge Summary\nPatient Name: Synthetic Test Patient"),
                "application/pdf",
            ),
        ),
    ]
    response = client.post("/api/claims", files=files)

    assert response.status_code == 202
    created = response.json()
    assert created["status"] == "queued"
    assert len(created["document_ids"]) == 2
    assert created["status_url"] == f"/api/jobs/{created['job_id']}"

    job = client.get(created["status_url"]).json()
    assert job["status"] == "ready"
    assert job["progress"] == 100
    assert job["processed_documents"] == 2

    claims = client.get("/api/claims").json()
    assert len(claims) == 1
    assert claims[0]["claim_id"] == created["claim_id"]
    assert claims[0]["document_count"] == 2

    documents = client.get(f"/api/claims/{created['claim_id']}/documents").json()
    assert {document["original_filename"] for document in documents} == {
        "invoice.pdf",
        "summary.pdf",
    }
    assert {document["status"] for document in documents} == {"ready"}
    assert {document["classification"] for document in documents} == {"bill", "discharge"}

    details = client.get(f"/api/claims/{created['claim_id']}").json()
    extracted_name = details["extracted_information"]["patient_name"][0]
    assert extracted_name["value"] == "Synthetic Test Patient"
    assert extracted_name["source_document_id"] in created["document_ids"]
    assert extracted_name["source_page"] == 1
    assert extracted_name["confidence"] is not None
    assert extracted_name["method"] == "label_regex:native_pdf_text"


def test_invalid_file_type_is_rejected(client) -> None:
    response = client.post(
        "/api/claims",
        files=[("files", ("notes.txt", b"not a supported file", "text/plain"))],
    )

    assert response.status_code == 400
    assert "Supported formats" in response.json()["detail"]
    assert client.get("/api/claims").json() == []


def test_claim_upload_is_backpressured_before_persistence(client, make_pdf) -> None:
    reservation = reserve_processing_slot()
    assert reservation is not None
    try:
        response = client.post(
            "/api/claims",
            files=[
                (
                    "files",
                    ("queued.pdf", make_pdf("Synthetic queued claim"), "application/pdf"),
                )
            ],
        )
    finally:
        reservation.release()

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Document processing capacity is busy; retry shortly"
    )
    assert response.headers["retry-after"] == "5"
    assert client.get("/api/claims").json() == []


def test_stale_processing_job_can_be_retried(client_factory, make_pdf) -> None:
    client, settings = client_factory()
    with client:
        created_response = client.post(
            "/api/claims",
            files=[("files", ("stalled.pdf", make_pdf("Synthetic bill"), "application/pdf"))],
        )
        created = created_response.json()

        factory = get_session_factory(settings.database_url)
        with factory() as session:
            job = session.get(ProcessingJob, created["job_id"])
            claim = session.get(Claim, created["claim_id"])
            document = session.get(Document, created["document_ids"][0])
            assert job is not None and claim is not None and document is not None
            job.status = "processing"
            job.progress = 0
            job.processed_documents = 0
            job.updated_at = datetime.now(timezone.utc) - timedelta(minutes=6)
            claim.status = "processing"
            document.status = "processing"
            session.commit()

        retried = client.post(
            f"/api/claims/{created['claim_id']}/retry-processing",
        )

        assert retried.status_code == 200
        status_response = client.get(f"/api/jobs/{created['job_id']}")
        assert status_response.json()["status"] == "ready"
        assert status_response.json()["attempt_count"] == 2
        assert client.get(created["status_url"]).json()["progress"] == 100


def test_cancelled_upload_cleans_up_previously_staged_documents(monkeypatch) -> None:
    first_staged = SimpleNamespace(file_size=10, sha256="synthetic-hash")
    staged_for_cleanup = []
    store_calls = 0

    async def store_upload(*args):
        nonlocal store_calls
        store_calls += 1
        if store_calls == 1:
            return first_staged
        raise asyncio.CancelledError()

    async def remove_staged_documents(staged, settings):
        staged_for_cleanup.extend(staged)

    monkeypatch.setattr(claims, "store_upload", store_upload)
    monkeypatch.setattr(
        claims,
        "remove_staged_documents_async",
        remove_staged_documents,
    )
    settings = SimpleNamespace(max_upload_files=2, max_total_upload_bytes=100)

    async def stage_uploads():
        await claims._stage_uploads([object(), object()], "claim-id", settings)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(stage_uploads())

    assert staged_for_cleanup == [first_staged]


def test_cancelled_claim_request_releases_processing_slot(monkeypatch) -> None:
    async def cancel_claim(*args):
        raise asyncio.CancelledError()

    monkeypatch.setattr(claims, "_create_claim", cancel_claim)

    async def create_claim():
        await claims.create_claim(BackgroundTasks(), [], None, None)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(create_claim())

    reservation = reserve_processing_slot()
    assert reservation is not None
    reservation.release()


@pytest.mark.parametrize(
    ("image_format", "filename", "content_type"),
    [
        ("PNG", "prescription.png", "image/png"),
        ("JPEG", "prescription.jpg", "image/jpeg"),
    ],
)
def test_image_upload_runs_local_ocr(
    client,
    image_format: str,
    filename: str,
    content_type: str,
) -> None:
    image = Image.new("RGB", (1000, 180), "white")
    ImageDraw.Draw(image).text((35, 60), "Patient Name: Synthetic Image Patient", fill="black")
    image_buffer = BytesIO()
    image.save(image_buffer, format=image_format)

    response = client.post(
        "/api/claims",
        files=[("files", (filename, image_buffer.getvalue(), content_type))],
    )
    created = response.json()
    job = client.get(created["status_url"]).json()
    details = client.get(f"/api/claims/{created['claim_id']}").json()

    patient_name = details["extracted_information"]["patient_name"][0]
    assert response.status_code == 202
    assert job["status"] == "ready"
    assert details["documents"][0]["classification"] == "prescription"
    assert patient_name["value"] == "Synthetic Image Patient"
    assert patient_name["method"] == "label_regex:rapidocr_onnxruntime"


def test_ocr_initialization_import_error_is_retried_and_logs_are_sanitized(
    client,
    caplog,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rapidocr_onnxruntime
    from backend.app.modules.ocr_classification import ocr as ocr_module

    def fail_initialization(**_options: object) -> None:
        raise ImportError("libGL.so.1: cannot open shared object file")

    monkeypatch.setattr(ocr_module, "_SHARED_ENGINE", None)
    monkeypatch.setattr(rapidocr_onnxruntime, "RapidOCR", fail_initialization)
    caplog.set_level(
        logging.WARNING,
        logger="backend.app.modules.document_ingestion.processing",
    )

    image = Image.new("RGB", (80, 40), "white")
    image_buffer = BytesIO()
    image.save(image_buffer, format="JPEG")
    response = client.post(
        "/api/claims",
        files=[
            (
                "files",
                (
                    "Synthetic Patient Private Name.jpg",
                    image_buffer.getvalue(),
                    "image/jpeg",
                ),
            )
        ],
    )
    created = response.json()
    job = client.get(created["status_url"]).json()
    document = client.get(
        f"/api/claims/{created['claim_id']}/documents"
    ).json()[0]
    attempts = [
        record
        for record in caplog.records
        if record.getMessage() == "document_processing_attempt_failed"
    ]
    terminal_failures = [
        record
        for record in caplog.records
        if record.getMessage() == "document_processing_failed"
    ]

    assert response.status_code == 202
    assert job["status"] == "failed"
    assert document["processing_attempts"] == 2
    assert document["error_message"] == "ImportError: document processing failed"
    assert [record.attempt for record in attempts] == [1, 2]
    assert all(record.error_type == "ImportError" for record in attempts)
    assert all(record.document_filename == "<redacted>.jpg" for record in attempts)
    assert all(record.document_id and record.job_id for record in attempts)
    assert all(record.exc_info is not None for record in attempts)
    assert len(terminal_failures) == 1
    assert terminal_failures[0].exc_info is not None
    assert "libGL.so.1" in caplog.text
    assert "Synthetic Patient Private Name" not in caplog.text


def test_invalid_file_signature_is_rejected(client) -> None:
    response = client.post(
        "/api/claims",
        files=[("files", ("fake.pdf", b"not a PDF", "application/pdf"))],
    )

    assert response.status_code == 400
    assert "does not match PDF" in response.json()["detail"]


def test_upload_size_limit_is_enforced(client_factory, make_pdf) -> None:
    test_client, _settings = client_factory(max_upload_bytes=32)
    with test_client:
        response = test_client.post(
            "/api/claims",
            files=[("files", ("large.pdf", make_pdf("A" * 200), "application/pdf"))],
        )

    assert response.status_code == 413


def test_duplicate_content_in_same_claim_is_rejected(client, make_pdf) -> None:
    document = make_pdf("Medical Bill\nTotal Billed: 100.00")
    response = client.post(
        "/api/claims",
        files=[
            ("files", ("first.pdf", document, "application/pdf")),
            ("files", ("duplicate.pdf", document, "application/pdf")),
        ],
    )

    assert response.status_code == 409
    assert client.get("/api/claims").json() == []


def test_missing_values_are_returned_as_null(client, make_pdf) -> None:
    response = client.post(
        "/api/claims",
        files=[("files", ("other.pdf", make_pdf("An unlabeled note."), "application/pdf"))],
    )
    claim_id = response.json()["claim_id"]
    details = client.get(f"/api/claims/{claim_id}").json()

    for field_name, field_values in details["extracted_information"].items():
        assert field_values == [
            {
                "field_name": field_name,
                "value": None,
                "source_document_id": None,
                "source_page": None,
                "confidence": None,
                "method": None,
            }
        ]


def test_failed_document_is_retried_and_job_reports_failure(
    client, make_pdf, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_processing(*_args, **_kwargs) -> None:
        raise ValueError("synthetic processing failure")

    monkeypatch.setattr(processing, "process_document", fail_processing)
    response = client.post(
        "/api/claims",
        files=[("files", ("broken.pdf", make_pdf("Synthetic text document."), "application/pdf"))],
    )
    created = response.json()

    job = client.get(created["status_url"]).json()
    document = client.get(f"/api/claims/{created['claim_id']}/documents").json()[0]
    assert job["status"] == "failed"
    assert job["progress"] == 100
    assert len(job["errors"]) == 1
    assert document["status"] == "failed"
    assert document["processing_attempts"] == 2


def test_one_document_failure_does_not_fail_other_documents(
    client, make_pdf, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_process_document = processing.process_document

    def fail_one_document(session, document, settings, ocr) -> None:
        if document.original_filename == "fails.pdf":
            raise RuntimeError("synthetic document failure")
        original_process_document(session, document, settings, ocr)

    monkeypatch.setattr(processing, "process_document", fail_one_document)
    response = client.post(
        "/api/claims",
        files=[
            ("files", ("works.pdf", make_pdf("Medical Bill\nTotal Billed: 200.00"), "application/pdf")),
            ("files", ("fails.pdf", make_pdf("Synthetic text document."), "application/pdf")),
        ],
    )
    created = response.json()

    job = client.get(created["status_url"]).json()
    documents = client.get(f"/api/claims/{created['claim_id']}/documents").json()
    assert job["status"] == "ready"
    assert job["processed_documents"] == 2
    assert len(job["errors"]) == 1
    assert {document["status"] for document in documents} == {"ready", "failed"}

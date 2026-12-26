"""R2-compatible storage, policy-source, and deployment configuration tests."""

import asyncio
from io import BytesIO
from pathlib import Path
from threading import Event

import pytest
import yaml
from botocore.exceptions import ClientError
from fastapi import UploadFile
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.routes import adjudication as adjudication_route
from backend.app.core import object_storage
from backend.app.core.config import Settings
from backend.app.core.object_storage import ObjectStorageError
from backend.app.db.models import (
    Claim,
    Document,
    PolicyClause,
    PolicySource,
    ProcessingJob,
)
from backend.app.db.session import (
    get_session_factory,
    initialize_database,
)
from backend.app.modules.adjudication.models import Plan
from backend.app.modules.document_ingestion.processing import (
    DocumentHashMismatchError,
    DocumentSizeMismatchError,
    DocumentTooLargeError,
    _materialize_document,
    process_job,
    process_document,
)
from backend.app.modules.document_ingestion import storage as document_storage
from backend.app.modules.document_ingestion.storage import (
    StagedDocument,
    remove_staged_documents,
    remove_staged_documents_async,
    store_upload,
)
from backend.app.modules.evaluation_hook import (
    processing as hook_processing,
    remote_files,
)
from backend.app.modules.ocr_classification.ocr import RapidOCREngine
from backend.app.modules.policy.ingestion import ingest_policy_sources
from backend.app.modules.policy import ingestion as policy_ingestion
from backend.app.modules.policy import reasoning as policy_reasoning
from backend.app.modules.policy.reasoning import validate_policy_citation
from backend.app.modules.policy.retrieval import (
    PolicyRetrievalResult,
    retrieve_policy_clauses,
)


class _FakePaginator:
    def __init__(self, storage: "_FakeS3") -> None:
        self._storage = storage

    def paginate(self, *, Bucket: str, Prefix: str):
        yield {
            "Contents": [
                {"Key": key}
                for bucket, key in self._storage.objects
                if bucket == Bucket and key.startswith(Prefix)
            ]
        }


class _FakeS3:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.fail_upload = False
        self.fail_upload_after_write = False
        self.fail_head = False
        self.delete_failures: set[tuple[str, str]] = set()
        self.delete_attempts: list[tuple[str, str]] = []
        self.read_count = 0

    def upload_fileobj(self, fileobj, bucket, key, *, ExtraArgs):
        content = fileobj.read()
        if self.fail_upload:
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "denied"}},
                "PutObject",
            )
        assert ExtraArgs["ContentType"]
        self.objects[(bucket, key)] = content
        if self.fail_upload_after_write:
            raise ClientError(
                {"Error": {"Code": "RequestTimeout", "Message": "uncertain"}},
                "PutObject",
            )

    def download_file(self, bucket, key, filename):
        Path(filename).write_bytes(self.objects[(bucket, key)])

    def get_object(self, *, Bucket, Key):
        self.read_count += 1
        content = self.objects[(Bucket, Key)]
        return {"Body": BytesIO(content), "ContentLength": len(content)}

    def delete_object(self, *, Bucket, Key):
        self.delete_attempts.append((Bucket, Key))
        if (Bucket, Key) in self.delete_failures:
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "denied"}},
                "DeleteObject",
            )
        self.objects.pop((Bucket, Key), None)

    def get_paginator(self, _operation):
        return _FakePaginator(self)

    def head_bucket(self, *, Bucket):
        if self.fail_head:
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "denied"}},
                "HeadBucket",
            )
        assert Bucket
        return {}


@pytest.fixture
def fake_s3(monkeypatch: pytest.MonkeyPatch) -> _FakeS3:
    storage = _FakeS3()
    monkeypatch.setattr(object_storage, "_create_client", lambda *_args: storage)
    return storage


def _s3_settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        "database_url": f"sqlite:///{(tmp_path / 'claims.db').as_posix()}",
        "upload_dir": tmp_path / "local-uploads",
        "policy_source_dir": tmp_path / "local-policies",
        "object_storage_backend": "s3",
        "object_storage_endpoint_url": "https://account.r2.cloudflarestorage.com",
        "object_storage_bucket": "starr-demo",
        "object_storage_access_key_id": "synthetic-access-key",
        "object_storage_secret_access_key": "synthetic-secret-key",
        "object_storage_prefix": "claims-demo",
    }
    values.update(overrides)
    return Settings(**values)


def test_s3_upload_and_processing_materialize_without_local_persistence(
    tmp_path, fake_s3, make_pdf
) -> None:
    settings = _s3_settings(tmp_path)
    content = make_pdf("Synthetic claim document")
    staged = asyncio.run(
        store_upload(
            UploadFile(file=BytesIO(content), filename="claim.pdf"),
            "claim-123",
            settings,
        )
    )

    assert staged.storage_path.startswith("claims-demo/claims/claim-123/")
    assert fake_s3.objects[("starr-demo", staged.storage_path)] == content
    assert not settings.upload_dir.exists()
    with _materialize_document(settings, staged.storage_path) as path:
        assert path.read_bytes() == content
    remove_staged_documents([staged], settings)
    assert ("starr-demo", staged.storage_path) not in fake_s3.objects


def test_s3_document_processing_passes_verified_original_image_bytes_to_ocr(
    tmp_path, fake_s3
) -> None:
    settings = _s3_settings(tmp_path)
    image_buffer = BytesIO()
    Image.new("RGB", (32, 24), "white").save(image_buffer, format="JPEG")
    content = image_buffer.getvalue()
    staged = asyncio.run(
        store_upload(
            UploadFile(file=BytesIO(content), filename="claim.jpg"),
            "claim-123",
            settings,
        )
    )

    class RecordingOCR:
        received_bytes: bytes | None = None

        def recognize(self, image_bytes: bytes) -> tuple[str, float]:
            self.received_bytes = image_bytes
            return "Patient Name: Synthetic R2 Patient", 0.99

    ocr = RecordingOCR()
    document = Document(
        id=staged.document_id,
        claim_id="claim-123",
        original_filename=staged.original_filename,
        content_type=staged.content_type,
        file_size=staged.file_size,
        sha256=staged.sha256,
        storage_path=staged.storage_path,
    )

    process_document(None, document, settings, ocr)

    assert ocr.received_bytes == content
    assert document.pages[0].text == "Patient Name: Synthetic R2 Patient"


def test_s3_upload_failure_does_not_fall_back_to_local_storage(
    tmp_path, fake_s3, make_pdf
) -> None:
    settings = _s3_settings(tmp_path)
    fake_s3.fail_upload = True

    with pytest.raises(ObjectStorageError, match="upload failed"):
        asyncio.run(
            store_upload(
                UploadFile(
                    file=BytesIO(make_pdf("Synthetic claim document")),
                    filename="claim.pdf",
                ),
                "claim-123",
                settings,
            )
        )

    assert fake_s3.objects == {}
    assert not settings.upload_dir.exists()


def test_s3_upload_that_fails_after_write_deletes_the_ambiguous_object(
    tmp_path, fake_s3, make_pdf
) -> None:
    settings = _s3_settings(tmp_path)
    fake_s3.fail_upload_after_write = True

    with pytest.raises(ObjectStorageError, match="upload failed"):
        asyncio.run(
            store_upload(
                UploadFile(file=BytesIO(make_pdf("Synthetic document")), filename="claim.pdf"),
                "claim-123",
                settings,
            )
        )

    assert fake_s3.objects == {}
    assert len(fake_s3.delete_attempts) == 1


def test_async_storage_adapters_offload_boto_operations(
    tmp_path,
    fake_s3,
    make_pdf,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _s3_settings(tmp_path)
    content = make_pdf("Synthetic async storage document")
    loop_progress = Event()

    def wait_for_event_loop_progress(operation):
        def wrapped(*args, **kwargs):
            assert loop_progress.wait(timeout=1), (
                f"{operation} blocked the event loop"
            )
            return operation(*args, **kwargs)

        return wrapped

    monkeypatch.setattr(
        object_storage,
        "upload_file",
        wait_for_event_loop_progress(object_storage.upload_file),
    )

    async def mark_loop_progress() -> None:
        await asyncio.sleep(0)
        loop_progress.set()

    async def run_storage_calls() -> None:
        marker = asyncio.create_task(mark_loop_progress())
        staged = await store_upload(
            UploadFile(file=BytesIO(content), filename="claim.pdf"),
            "claim-123",
            settings,
        )
        await marker

        loop_progress.clear()
        original_download = object_storage.download_file
        monkeypatch.setattr(
            object_storage,
            "download_file",
            wait_for_event_loop_progress(original_download),
        )
        destination = tmp_path / "downloaded.pdf"
        marker = asyncio.create_task(mark_loop_progress())
        await object_storage.download_file_async(
            settings,
            staged.storage_path,
            destination,
            max_bytes=settings.max_upload_bytes,
        )
        await marker
        assert destination.read_bytes() == content

        loop_progress.clear()
        original_delete = document_storage.delete_object
        monkeypatch.setattr(
            document_storage,
            "delete_object",
            wait_for_event_loop_progress(original_delete),
        )
        marker = asyncio.create_task(mark_loop_progress())
        failures = await remove_staged_documents_async([staged], settings)
        await marker
        assert failures == []

    asyncio.run(run_storage_calls())


def test_cancelled_upload_waits_for_remote_write_then_removes_object(
    tmp_path,
    fake_s3,
    make_pdf,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _s3_settings(tmp_path)
    upload_started = Event()
    finish_upload = Event()
    original_upload = object_storage.upload_file

    def delayed_upload(*args, **kwargs):
        upload_started.set()
        if not finish_upload.wait(timeout=2):
            raise TimeoutError("synthetic upload release timed out")
        original_upload(*args, **kwargs)

    monkeypatch.setattr(object_storage, "upload_file", delayed_upload)

    async def cancel_after_upload_starts() -> None:
        task = asyncio.create_task(
            store_upload(
                UploadFile(
                    file=BytesIO(make_pdf("Synthetic cancellation")),
                    filename="claim.pdf",
                ),
                "claim-123",
                settings,
            )
        )
        assert await asyncio.to_thread(upload_started.wait, 1)
        task.cancel()
        finish_upload.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_after_upload_starts())

    assert fake_s3.objects == {}
    assert len(fake_s3.delete_attempts) == 1


def test_staged_cleanup_attempts_every_object_after_a_delete_failure(
    tmp_path, fake_s3
) -> None:
    settings = _s3_settings(tmp_path)
    documents = [
        StagedDocument(
            document_id=f"document-{index}",
            original_filename=f"claim-{index}.pdf",
            content_type="application/pdf",
            file_size=1,
            sha256="0" * 64,
            storage_path=f"claims-demo/claims/claim/{index}.pdf",
        )
        for index in range(2)
    ]
    for document in documents:
        fake_s3.objects[("starr-demo", document.storage_path)] = b"x"
    fake_s3.delete_failures.add(("starr-demo", documents[0].storage_path))

    failed = remove_staged_documents(documents, settings)

    assert failed == [documents[0].document_id]
    assert fake_s3.delete_attempts == [
        ("starr-demo", documents[0].storage_path),
        ("starr-demo", documents[1].storage_path),
    ]
    assert ("starr-demo", documents[0].storage_path) in fake_s3.objects
    assert ("starr-demo", documents[1].storage_path) not in fake_s3.objects


def test_document_processing_rejects_hash_size_and_upload_limit_mismatches(
    tmp_path, fake_s3, make_pdf
) -> None:
    settings = _s3_settings(tmp_path)
    content = make_pdf("Synthetic integrity document")
    staged = asyncio.run(
        store_upload(
            UploadFile(file=BytesIO(content), filename="claim.pdf"),
            "claim-123",
            settings,
        )
    )

    def document(*, file_size: int = len(content), sha256: str = staged.sha256):
        return Document(
            id=staged.document_id,
            claim_id="claim-123",
            original_filename=staged.original_filename,
            content_type=staged.content_type,
            file_size=file_size,
            sha256=sha256,
            storage_path=staged.storage_path,
        )

    with pytest.raises(DocumentHashMismatchError, match="SHA-256"):
        process_document(
            None,
            document(sha256="0" * 64),
            settings,
            RapidOCREngine(),
        )

    with pytest.raises(DocumentSizeMismatchError, match="size"):
        process_document(
            None,
            document(file_size=len(content) + 1),
            settings,
            RapidOCREngine(),
        )

    settings.max_upload_bytes = len(content) - 1
    with pytest.raises(DocumentTooLargeError, match="configured upload size limit"):
        process_document(None, document(), settings, RapidOCREngine())


def test_integrity_failure_is_persisted_without_document_contents(
    tmp_path, fake_s3, make_pdf
) -> None:
    settings = _s3_settings(tmp_path, processing_max_attempts=1)
    initialize_database(settings)
    content = make_pdf("Synthetic private document text")
    staged = asyncio.run(
        store_upload(
            UploadFile(file=BytesIO(content), filename="claim.pdf"),
            "claim-123",
            settings,
        )
    )
    claim_id = "claim-123"
    job_id = "job-123"
    with get_session_factory(settings.database_url)() as session:
        claim = Claim(id=claim_id, status="queued")
        claim.documents.append(
            Document(
                id=staged.document_id,
                claim_id=claim_id,
                original_filename=staged.original_filename,
                content_type=staged.content_type,
                file_size=staged.file_size,
                sha256="0" * 64,
                storage_path=staged.storage_path,
                status="queued",
            )
        )
        session.add(claim)
        session.add(
            ProcessingJob(
                id=job_id,
                claim_id=claim_id,
                status="queued",
                total_documents=1,
            )
        )
        session.commit()

    process_job(job_id, settings)

    with get_session_factory(settings.database_url)() as session:
        stored = session.get(Document, staged.document_id)
        assert stored is not None
        assert stored.status == "failed"
        assert "SHA-256" in stored.error_message
        assert "Synthetic private document text" not in stored.error_message


def test_readiness_requires_configured_object_store_access(
    fake_s3, client_factory
) -> None:
    client, _settings = client_factory(
        object_storage_backend="s3",
        object_storage_endpoint_url="https://account.r2.cloudflarestorage.com",
        object_storage_bucket="starr-demo",
        object_storage_access_key_id="synthetic-access-key",
        object_storage_secret_access_key="synthetic-secret-key",
    )

    with client:
        assert client.get("/readyz").json() == {"status": "ready"}
        fake_s3.fail_head = True
        assert client.get("/readyz").status_code == 503


def test_claim_upload_remains_processable_after_app_restart(
    tmp_path, fake_s3, client_factory, make_pdf
) -> None:
    settings_values = {
        "object_storage_backend": "s3",
        "object_storage_endpoint_url": "https://account.r2.cloudflarestorage.com",
        "object_storage_bucket": "starr-demo",
        "object_storage_access_key_id": "synthetic-access-key",
        "object_storage_secret_access_key": "synthetic-secret-key",
        "object_storage_prefix": "claims-demo",
    }
    first_client, settings = client_factory(**settings_values)
    pdf = make_pdf("Medical Bill\nTotal Billed: 1250.00")
    with first_client:
        created = first_client.post(
            "/api/claims",
            files=[("files", ("bill.pdf", pdf, "application/pdf"))],
        ).json()
        job = first_client.get(created["status_url"]).json()
        assert job["status"] == "ready"

    restarted_client, _reloaded_settings = client_factory(**settings_values)
    with restarted_client:
        details = restarted_client.get(f"/api/claims/{created['claim_id']}").json()
        assert details["documents"][0]["document_id"] == created["document_ids"][0]

    with get_session_factory(settings.database_url)() as session:
        document = session.get(Document, created["document_ids"][0])
        assert document is not None
        process_document(session, document, settings, RapidOCREngine())
        assert any(page.text == "Medical Bill\nTotal Billed: 1250.00" for page in document.pages)
        assert ("starr-demo", document.storage_path) in fake_s3.objects

    assert not settings.upload_dir.exists()


def test_ambiguous_claim_commit_preserves_objects_and_recovers_processing(
    fake_s3, client_factory, make_pdf, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings = client_factory(
        object_storage_backend="s3",
        object_storage_endpoint_url="https://account.r2.cloudflarestorage.com",
        object_storage_bucket="starr-demo",
        object_storage_access_key_id="synthetic-access-key",
        object_storage_secret_access_key="synthetic-secret-key",
    )
    original_commit = Session.commit
    raised_after_commit = False

    def commit_then_lose_acknowledgement(session: Session) -> None:
        nonlocal raised_after_commit
        contains_claim = any(isinstance(item, Claim) for item in session.new)
        original_commit(session)
        if contains_claim and not raised_after_commit:
            raised_after_commit = True
            raise RuntimeError("synthetic commit acknowledgement loss")

    monkeypatch.setattr(Session, "commit", commit_then_lose_acknowledgement)
    with client:
        response = client.post(
            "/api/claims",
            files=[("files", ("claim.pdf", make_pdf("Synthetic claim"), "application/pdf"))],
        )
        status = client.get(response.json()["status_url"]).json()

    assert response.status_code == 202
    assert status["status"] == "ready"
    assert len(fake_s3.objects) == 1


def test_s3_startup_rejects_existing_local_document_and_policy_references(
    tmp_path,
) -> None:
    database_url = f"sqlite:///{(tmp_path / 'claims.db').as_posix()}"
    local_settings = Settings(
        database_url=database_url,
        upload_dir=tmp_path / "local-uploads",
        policy_source_dir=tmp_path / "local-policies",
        object_storage_backend="local",
    )
    initialize_database(local_settings)
    with get_session_factory(database_url)() as session:
        claim = Claim(id="legacy-claim", status="ready")
        claim.documents.append(
            Document(
                id="legacy-document",
                claim_id=claim.id,
                original_filename="legacy.pdf",
                content_type="application/pdf",
                file_size=1,
                sha256="0" * 64,
                storage_path="legacy-claim/legacy-document.pdf",
                status="ready",
            )
        )
        session.add(claim)
        session.add(
            PolicySource(
                policy_name="Legacy policy",
                source_filename="legacy-policy.pdf",
                source_reference="data/policies/legacy-policy.pdf",
                sha256="1" * 64,
                page_count=1,
                ingestion_status="ready",
                ingestion_warnings=[],
            )
        )
        session.commit()

    # Existing local references remain valid when local storage stays selected.
    initialize_database(local_settings)

    with pytest.raises(
        RuntimeError,
        match="1 document and 1 policy references",
    ):
        initialize_database(_s3_settings(tmp_path))


def test_evaluation_hook_keeps_remote_documents_in_object_storage(
    tmp_path, fake_s3, client_factory, make_pdf, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adjudication_route, "validate_remote_url", lambda _url: None)
    monkeypatch.setattr(
        hook_processing,
        "download_remote_file",
        lambda *_args, **_kwargs: remote_files.RemoteFile(
            "remote-claim.pdf",
            make_pdf("Synthetic remote bill\nTotal Billed: 850.00"),
        ),
    )
    client, settings = client_factory(
        evaluation_api_enabled=True,
        object_storage_backend="s3",
        object_storage_endpoint_url="https://account.r2.cloudflarestorage.com",
        object_storage_bucket="starr-demo",
        object_storage_access_key_id="synthetic-access-key",
        object_storage_secret_access_key="synthetic-secret-key",
        object_storage_prefix="claims-demo",
    )
    with client:
        accepted = client.post(
            "/api/eval/claims",
            json={
                "claim_id": "S3-CLAIM-001",
                "policy_number": "SYNTHETIC-POLICY",
                "files": ["https://example.com/synthetic.pdf"],
                "network": True,
            },
        ).json()
        status = client.get(accepted["status_url"]).json()

    assert status["status"] == "ready"
    assert status["result"]["claim_type"] == "unknown"
    stored_keys = [key for bucket, key in fake_s3.objects if bucket == "starr-demo"]
    assert len(stored_keys) == 1
    assert stored_keys[0].startswith("claims-demo/claims/")
    assert not settings.upload_dir.exists()


def test_evaluation_hook_recovers_an_ambiguous_document_commit(
    fake_s3,
    client_factory,
    make_pdf,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(adjudication_route, "validate_remote_url", lambda _url: None)
    monkeypatch.setattr(
        hook_processing,
        "download_remote_file",
        lambda *_args, **_kwargs: remote_files.RemoteFile(
            "remote-claim.pdf",
            make_pdf("Synthetic remote bill"),
        ),
    )
    client, _settings = client_factory(
        evaluation_api_enabled=True,
        object_storage_backend="s3",
        object_storage_endpoint_url="https://account.r2.cloudflarestorage.com",
        object_storage_bucket="starr-demo",
        object_storage_access_key_id="synthetic-access-key",
        object_storage_secret_access_key="synthetic-secret-key",
    )
    original_commit = Session.commit
    raised_after_commit = False

    def commit_then_lose_acknowledgement(session: Session) -> None:
        nonlocal raised_after_commit
        contains_claim = any(isinstance(item, Claim) for item in session.new)
        original_commit(session)
        if contains_claim and not raised_after_commit:
            raised_after_commit = True
            raise RuntimeError("synthetic commit acknowledgement loss")

    monkeypatch.setattr(Session, "commit", commit_then_lose_acknowledgement)
    with client:
        accepted = client.post(
            "/api/eval/claims",
            json={
                "claim_id": "AMBIGUOUS-COMMIT",
                "policy_number": "SYNTHETIC-POLICY",
                "files": ["https://example.com/synthetic.pdf"],
                "network": True,
            },
        ).json()
        status = client.get(accepted["status_url"]).json()

    assert raised_after_commit
    assert status["status"] == "ready"
    assert len(fake_s3.objects) == 1


def test_policy_pdfs_ingest_and_citations_resolve_from_s3(
    tmp_path, fake_s3, make_pdf
) -> None:
    settings = _s3_settings(tmp_path)
    key = "claims-demo/policies/smart-policy.pdf"
    fake_s3.objects[("starr-demo", key)] = make_pdf(
        "Starr Smart Health: Policy Wording\n"
        "UIN STHHLIP26001V05\n"
        "1. General\n"
        "1.1 Coverage. Synthetic policy wording for testing."
    )
    initialize_database(settings)
    session = get_session_factory(settings.database_url)()
    try:
        report = ingest_policy_sources(session, settings)
        source = session.scalar(select(PolicySource))
        clause = session.scalar(select(PolicyClause))
        assert report.source_count == 1
        assert source is not None
        assert source.source_reference == f"s3://starr-demo/{key}"
        assert clause is not None

        retrieval = retrieve_policy_clauses(
            session,
            policy_plan=Plan.SMART,
            policy_identifier="STHHLIP26001V05",
            question="synthetic wording",
        )
        assert retrieval.citations
        assert validate_policy_citation(session, retrieval.citations[0], settings)
    finally:
        session.close()

    assert not settings.upload_dir.exists()


def test_policy_citation_validation_reuses_source_bytes(
    tmp_path, fake_s3, make_pdf, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _s3_settings(tmp_path)
    key = "claims-demo/policies/smart-policy.pdf"
    fake_s3.objects[("starr-demo", key)] = make_pdf(
        "Starr Smart Health: Policy Wording\n"
        "UIN STHHLIP26001V05\n"
        "1. General\n"
        "1.1 Coverage. Synthetic policy wording for testing."
    )
    initialize_database(settings)
    with get_session_factory(settings.database_url)() as session:
        ingest_policy_sources(session, settings)
        retrieval = retrieve_policy_clauses(
            session,
            policy_plan=Plan.SMART,
            policy_identifier="STHHLIP26001V05",
            question="synthetic wording",
        )
        citation = retrieval.citations[0]
        monkeypatch.setattr(
            policy_reasoning,
            "retrieve_policy_clauses",
            lambda *_args, **_kwargs: PolicyRetrievalResult(
                citations=(citation, citation),
                missing_information=(),
            ),
        )
        fake_s3.read_count = 0

        response = policy_reasoning.reason_about_policy(
            session,
            settings,
            policy_plan=Plan.SMART,
            policy_identifier="STHHLIP26001V05",
            facts=[],
            result=None,
        )

    assert response.status == "provider_unavailable"
    assert fake_s3.read_count == 1


def test_policy_ingestion_rejects_oversized_r2_pdf(
    tmp_path, fake_s3, make_pdf, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _s3_settings(tmp_path)
    initialize_database(settings)
    monkeypatch.setattr(policy_ingestion, "MAX_POLICY_PDF_BYTES", 32)
    key = "claims-demo/policies/oversized.pdf"
    fake_s3.objects[("starr-demo", key)] = make_pdf("Synthetic oversized policy")

    with get_session_factory(settings.database_url)() as session:
        with pytest.raises(ObjectStorageError, match="size limit"):
            ingest_policy_sources(session, settings)


def test_render_blueprint_uses_free_single_instance_and_external_persistent_services() -> None:
    root = Path(__file__).resolve().parents[2]
    manifest = yaml.safe_load((root / "render.yaml").read_text(encoding="utf-8"))
    services = manifest["services"]
    assert len(services) == 1
    service = services[0]
    environment = {item["key"]: item for item in service["envVars"]}

    assert service["plan"] == "free"
    assert service["numInstances"] == 1
    assert "disk" not in service
    assert "databases" not in manifest
    assert environment["DATABASE_URL"] == {"key": "DATABASE_URL", "sync": False}
    assert environment["OBJECT_STORAGE_BACKEND"]["value"] == "s3"
    for name in (
        "OBJECT_STORAGE_ENDPOINT_URL",
        "OBJECT_STORAGE_BUCKET",
        "OBJECT_STORAGE_ACCESS_KEY_ID",
        "OBJECT_STORAGE_SECRET_ACCESS_KEY",
    ):
        assert environment[name].get("sync") is False
        assert "value" not in environment[name]

    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    entrypoint = (root / "docker-entrypoint.sh").read_text(encoding="utf-8")
    assert "/var/lib/starr" not in dockerfile + entrypoint

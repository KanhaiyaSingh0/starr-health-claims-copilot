"""Regression tests for resuming database-backed claim jobs after restarts."""

from backend.app.core.config import Settings
from backend.app.db.models import Claim, Document, ProcessingJob
from backend.app.db.session import get_session_factory, initialize_database
from backend.app.modules.document_ingestion.processing import (
    next_queued_processing_job_id,
    recover_interrupted_processing_jobs,
)


def test_interrupted_jobs_return_to_queue_for_single_worker(tmp_path) -> None:
    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'recovery.db').as_posix()}",
        upload_dir=tmp_path / "uploads",
    )
    initialize_database(settings)
    factory = get_session_factory(settings.database_url)

    with factory() as session:
        claim = Claim(id="claim-restart", status="processing")
        job = ProcessingJob(
            id="job-restart",
            claim_id=claim.id,
            status="processing",
            progress=40,
            total_documents=2,
            processed_documents=1,
            attempt_count=1,
            error_message="stale error",
            errors=[{"document_id": "old", "filename": "old.pdf", "message": "old"}],
        )
        claim.documents.extend(
            [
                Document(
                    id="doc-active",
                    claim_id=claim.id,
                    original_filename="active.pdf",
                    content_type="application/pdf",
                    file_size=1,
                    sha256="a" * 64,
                    storage_path="claims/claim-restart/active.pdf",
                    status="processing",
                    error_message="stale error",
                ),
                Document(
                    id="doc-waiting",
                    claim_id=claim.id,
                    original_filename="waiting.pdf",
                    content_type="application/pdf",
                    file_size=1,
                    sha256="b" * 64,
                    storage_path="claims/claim-restart/waiting.pdf",
                    status="queued",
                ),
            ]
        )
        session.add_all([claim, job])
        session.commit()

    assert recover_interrupted_processing_jobs(settings) == 1
    assert next_queued_processing_job_id(settings) == "job-restart"

    with factory() as session:
        claim = session.get(Claim, "claim-restart")
        job = session.get(ProcessingJob, "job-restart")
        assert claim is not None and claim.status == "queued"
        assert job is not None
        assert job.status == "queued"
        assert job.progress == 0
        assert job.processed_documents == 0
        assert job.error_message is None
        assert job.errors == []
        assert {document.status for document in claim.documents} == {"queued"}
        assert all(document.error_message is None for document in claim.documents)

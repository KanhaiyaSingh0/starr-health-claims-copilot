"""Persistent background job runner for document classification and extraction."""

import hashlib
import logging
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.config import Settings
from backend.app.core.object_storage import ObjectTooLargeError, download_file
from backend.app.db.models import (
    Claim,
    Document,
    DocumentPage,
    ExtractionResult,
    ProcessingJob,
)
from backend.app.db.session import get_session_factory
from backend.app.modules.extraction.service import extract_fields
from backend.app.modules.fraud_detection.service import analyze_and_persist_claim
from backend.app.modules.ocr_classification.classifier import classify_document
from backend.app.modules.ocr_classification.ocr import (
    OCRAdapter,
    extract_document_pages,
    get_rapid_ocr_engine,
)

logger = logging.getLogger(__name__)
_HASH_CHUNK_SIZE = 64 * 1024
_SAFE_LOG_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg"}


class DocumentIntegrityError(ValueError):
    """A stored document does not match its upload metadata."""


class DocumentSizeMismatchError(DocumentIntegrityError):
    """A stored document size differs from its upload metadata."""


class DocumentHashMismatchError(DocumentIntegrityError):
    """A stored document hash differs from its upload hash."""


class DocumentTooLargeError(DocumentIntegrityError):
    """A stored document exceeds the configured upload size limit."""


def _safe_log_filename(filename: str) -> str:
    extension = Path(filename).suffix.lower()
    return f"<redacted>{extension}" if extension in _SAFE_LOG_EXTENSIONS else "<redacted>"


def _resolve_storage_path(settings: Settings, relative_path: str) -> Path:
    root = settings.upload_dir.resolve()
    candidate = (root / relative_path).resolve()
    if root not in candidate.parents:
        raise ValueError("Stored document path is outside the upload directory")
    return candidate


@contextmanager
def _materialize_document(settings: Settings, storage_path: str) -> Iterator[Path]:
    if settings.object_storage_backend == "local":
        path = _resolve_storage_path(settings, storage_path)
        if not path.is_file():
            raise FileNotFoundError("Stored document is unavailable")
        yield path
        return

    expected_prefix = f"{settings.object_storage_prefix}/claims/"
    if not storage_path.startswith(expected_prefix):
        raise ValueError("Stored document key is outside the claim prefix")
    temporary = tempfile.NamedTemporaryFile(
        prefix="starr-document-",
        suffix=Path(storage_path).suffix,
        delete=False,
    )
    path = Path(temporary.name)
    temporary.close()
    try:
        try:
            download_file(
                settings,
                storage_path,
                path,
                max_bytes=settings.max_upload_bytes,
            )
        except ObjectTooLargeError as error:
            raise DocumentTooLargeError(
                "Stored document exceeds the configured upload size limit"
            ) from error
        yield path
    finally:
        path.unlink(missing_ok=True)


def _verify_document_integrity(
    path: Path,
    *,
    expected_size: int,
    expected_sha256: str,
    max_bytes: int,
) -> None:
    actual_size = path.stat().st_size
    if actual_size > max_bytes:
        raise DocumentTooLargeError(
            "Stored document exceeds the configured upload size limit"
        )
    if actual_size != expected_size:
        raise DocumentSizeMismatchError(
            "Stored document size does not match upload metadata"
        )

    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(_HASH_CHUNK_SIZE):
            digest.update(chunk)
    if digest.hexdigest() != expected_sha256:
        raise DocumentHashMismatchError(
            "Stored document SHA-256 does not match the upload hash"
        )


def process_document(
    session: Session,
    document: Document,
    settings: Settings,
    ocr: OCRAdapter,
) -> None:
    """Classify one stored document and persist page-provenanced fields."""
    with _materialize_document(settings, document.storage_path) as path:
        _verify_document_integrity(
            path,
            expected_size=document.file_size,
            expected_sha256=document.sha256,
            max_bytes=settings.max_upload_bytes,
        )
        pages = extract_document_pages(path, ocr)
    full_text = "\n".join(page.text for page in pages)
    classification = classify_document(
        full_text,
        filename=document.original_filename,
        content_type=document.content_type,
    )

    document.extractions.clear()
    document.pages.clear()
    # Delete old provenance rows before inserting replacements. SQLAlchemy may
    # otherwise insert the new page rows before flushing delete-orphan changes,
    # violating the per-document page-number uniqueness constraint on retries.
    if session is not None:
        session.flush()
    for page in pages:
        document.pages.append(
            DocumentPage(
                page_number=page.page_number,
                text=page.text,
                extraction_method=page.method,
                confidence=page.confidence,
            )
        )
    for extracted in extract_fields(pages):
        document.extractions.append(
            ExtractionResult(
                field_name=extracted.field_name,
                value=extracted.value,
                source_page=extracted.source_page,
                confidence=extracted.confidence,
                method=extracted.method,
            )
        )

    document.classification = classification.document_type
    document.classification_confidence = classification.confidence
    document.status = "ready"
    document.error_message = None


def _fail_document(
    session: Session,
    job_id: str,
    document_id: str,
    filename: str,
    error: Exception,
    terminal: bool,
) -> None:
    session.rollback()
    document = session.get(Document, document_id)
    job = session.get(ProcessingJob, job_id)
    if document is None or job is None:
        return

    if isinstance(error, DocumentIntegrityError):
        message = f"{type(error).__name__}: {error}"
    else:
        message = f"{type(error).__name__}: document processing failed"
    document.status = "failed" if terminal else "queued"
    document.error_message = message[:500]
    if terminal and not any(item["document_id"] == document.id for item in job.errors):
        job.errors = [
            *job.errors,
            {
                "document_id": document.id,
                "filename": filename,
                "message": message,
            },
        ]


def process_job(job_id: str, settings: Settings) -> None:
    """Process a persisted job; failures are isolated to their document."""
    factory = get_session_factory(settings.database_url)
    ocr = get_rapid_ocr_engine()
    with factory() as session:
        job = session.get(ProcessingJob, job_id)
        if job is None or job.status != "queued":
            return

        claim = session.get(Claim, job.claim_id)
        if claim is None:
            job.status = "failed"
            job.error_message = "Claim not found for processing job"
            session.commit()
            return

        job.status = "processing"
        job.attempt_count += 1
        claim.status = "processing"
        document_ids = list(
            session.scalars(
                select(Document.id)
                .where(Document.claim_id == claim.id)
                .order_by(Document.created_at, Document.id)
            )
        )
        session.commit()

        successful_documents = 0
        try:
            for document_id in document_ids:
                document = session.get(Document, document_id)
                if document is None:
                    continue

                processed = False
                last_error: Exception | None = None
                for attempt in range(1, max(1, settings.processing_max_attempts) + 1):
                    document.status = "processing"
                    document.processing_attempts += 1
                    session.commit()
                    try:
                        process_document(session, document, settings, ocr)
                        session.commit()
                        successful_documents += 1
                        processed = True
                        break
                    except Exception as error:
                        last_error = error
                        logger.warning(
                            "document_processing_attempt_failed",
                            extra={
                                "job_id": job_id,
                                "document_id": document_id,
                                "document_filename": _safe_log_filename(
                                    document.original_filename
                                ),
                                "attempt": attempt,
                                "error_type": type(error).__name__,
                            },
                            exc_info=True,
                        )
                        _fail_document(
                            session,
                            job_id,
                            document_id,
                            document.original_filename,
                            error,
                            terminal=attempt >= max(1, settings.processing_max_attempts),
                        )
                        session.commit()

                job = session.get(ProcessingJob, job_id)
                if job is None:
                    return
                job.processed_documents += 1
                job.progress = int(
                    job.processed_documents * 100 / max(job.total_documents, 1)
                )
                if not processed and last_error is not None:
                    logger.error(
                        "document_processing_failed",
                        extra={
                            "job_id": job_id,
                            "document_id": document_id,
                            "document_filename": _safe_log_filename(
                                document.original_filename
                            ),
                            "attempt": max(1, settings.processing_max_attempts),
                            "error_type": type(last_error).__name__,
                        },
                        exc_info=(
                            type(last_error),
                            last_error,
                            last_error.__traceback__,
                        ),
                    )
                session.commit()

            job = session.get(ProcessingJob, job_id)
            claim = session.get(Claim, claim.id)
            if job is None or claim is None:
                return
            job.status = "ready" if successful_documents else "failed"
            claim.status = job.status
            if not successful_documents:
                job.error_message = "All documents failed processing"
            elif job.errors:
                job.error_message = "One or more documents failed processing"
            job.progress = 100
            session.commit()
            if successful_documents:
                analyze_and_persist_claim(session, claim.id)
        except Exception as error:
            session.rollback()
            logger.exception(
                "processing_job_failed",
                extra={"job_id": job_id, "error_type": type(error).__name__},
            )
            failed_job = session.get(ProcessingJob, job_id)
            if failed_job is not None:
                failed_job.status = "failed"
                failed_job.error_message = "Processing job failed unexpectedly"
                failed_job.progress = 100
                failed_claim = session.get(Claim, failed_job.claim_id)
                if failed_claim is not None:
                    failed_claim.status = "failed"
                session.commit()


def recover_interrupted_processing_jobs(settings: Settings) -> int:
    """Return unfinished database jobs to the queue after a process restart.

    Processing runs in the web process, so a deployment or instance restart can
    stop a worker between database commits. The job and document rows are the
    durable queue; reset in-flight state so the startup worker can resume it.
    """
    factory = get_session_factory(settings.database_url)
    with factory() as session:
        jobs = list(
            session.scalars(
                select(ProcessingJob).where(
                    ProcessingJob.status.in_(("queued", "processing"))
                )
            )
        )
        recovered = 0
        for job in jobs:
            claim = session.get(Claim, job.claim_id)
            if claim is None:
                job.status = "failed"
                job.error_message = "Claim not found for processing job"
                job.progress = 100
                continue

            documents = list(
                session.scalars(
                    select(Document).where(Document.claim_id == claim.id)
                )
            )
            job.status = "queued"
            job.progress = 0
            job.processed_documents = 0
            job.error_message = None
            job.errors = []
            claim.status = "queued"
            for document in documents:
                document.status = "queued"
                document.error_message = None
            recovered += 1

        if jobs:
            session.commit()
        return recovered


def next_queued_processing_job_id(settings: Settings) -> str | None:
    """Return the oldest persisted job waiting for the single worker."""
    factory = get_session_factory(settings.database_url)
    with factory() as session:
        return session.scalar(
            select(ProcessingJob.id)
            .where(ProcessingJob.status == "queued")
            .order_by(ProcessingJob.created_at, ProcessingJob.id)
            .limit(1)
        )

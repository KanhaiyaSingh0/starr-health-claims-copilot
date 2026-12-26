"""Validated, generated-path storage for uploaded claim documents."""

import asyncio
import hashlib
import logging
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal
from uuid import uuid4

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.config import Settings
from backend.app.core.object_storage import (
    ObjectStorageError,
    claim_object_key,
    delete_object,
    delete_object_async,
    upload_file_async,
)
from backend.app.db.models import Claim, Document, ProcessingJob

logger = logging.getLogger(__name__)
_CHUNK_SIZE = 64 * 1024
_SIGNATURES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class FileValidationError(ValueError):
    """An upload name, type, signature, or content is invalid."""


class UploadTooLargeError(ValueError):
    """An upload exceeds the configured per-file size limit."""


def _unlink_staging_file(path: Path, document_id: str) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        logger.error(
            "staged_upload_file_cleanup_failed",
            extra={
                "document_id": document_id,
                "error_type": type(error).__name__,
            },
        )


async def _cleanup_failed_upload(
    *,
    object_storage: bool,
    storage_path: str | None,
    temporary_path: Path,
    final_path: Path | None,
    settings: Settings,
    document_id: str,
) -> None:
    if object_storage and storage_path is not None:
        try:
            await delete_object_async(settings, storage_path)
        except ObjectStorageError as error:
            logger.error(
                "failed_upload_object_cleanup_failed",
                extra={
                    "document_id": document_id,
                    "error_type": type(error).__name__,
                },
            )
    else:
        _unlink_staging_file(temporary_path, document_id)
        if final_path is not None:
            _unlink_staging_file(final_path, document_id)


@dataclass(frozen=True)
class StagedDocument:
    document_id: str
    original_filename: str
    content_type: str
    file_size: int
    sha256: str
    storage_path: str


def _safe_filename(filename: str | None) -> tuple[str, str]:
    if not filename or "\x00" in filename:
        raise FileValidationError("A valid filename is required")
    basename = PurePosixPath(filename.replace("\\", "/")).name
    extension = Path(basename).suffix.lower()
    if extension not in _SIGNATURES:
        raise FileValidationError("Supported formats are PDF, PNG, JPG, and JPEG")
    return basename[:255], extension


def _validate_signature(extension: str, prefix: bytes) -> None:
    if extension == ".pdf" and b"%PDF-" not in prefix[:1024]:
        raise FileValidationError("File content does not match PDF format")
    if extension == ".png" and not prefix.startswith(_PNG_SIGNATURE):
        raise FileValidationError("File content does not match PNG format")
    if extension in {".jpg", ".jpeg"} and not prefix.startswith(b"\xff\xd8\xff"):
        raise FileValidationError("File content does not match JPEG format")


async def store_upload(
    upload: UploadFile,
    claim_id: str,
    settings: Settings,
) -> StagedDocument:
    """Stream an upload to a generated path after signature and size checks."""
    original_filename, extension = _safe_filename(upload.filename)
    document_id = str(uuid4())
    object_storage = settings.object_storage_backend == "s3"
    if object_storage:
        temporary_path = Path(tempfile.gettempdir()) / f"starr-{document_id}.upload"
        final_path = None
    else:
        root = settings.upload_dir.resolve()
        claim_directory = root / claim_id
        claim_directory.mkdir(parents=True, exist_ok=True)
        temporary_path = claim_directory / f".{document_id}.upload"
        final_path = claim_directory / f"{document_id}{extension}"

    digest = hashlib.sha256()
    total_size = 0
    prefix = b""
    storage_path: str | None = None

    try:
        with temporary_path.open("xb") as target:
            while chunk := await upload.read(_CHUNK_SIZE):
                if not prefix:
                    prefix = chunk[:1024]
                    _validate_signature(extension, prefix)
                total_size += len(chunk)
                if total_size > settings.max_upload_bytes:
                    raise UploadTooLargeError(
                        f"File exceeds the {settings.max_upload_bytes}-byte size limit"
                    )
                digest.update(chunk)
                target.write(chunk)

        if total_size == 0:
            raise FileValidationError("Empty files are not accepted")
        if object_storage:
            storage_path = claim_object_key(
                settings,
                claim_id,
                document_id,
                extension,
            )
            await upload_file_async(
                settings,
                storage_path,
                temporary_path,
                _SIGNATURES[extension],
            )
        else:
            assert final_path is not None
            temporary_path.replace(final_path)
            storage_path = final_path.relative_to(root).as_posix()
    except asyncio.CancelledError:
        await _cleanup_failed_upload(
            object_storage=object_storage,
            storage_path=storage_path,
            temporary_path=temporary_path,
            final_path=final_path,
            settings=settings,
            document_id=document_id,
        )
        raise
    except Exception:
        await _cleanup_failed_upload(
            object_storage=object_storage,
            storage_path=storage_path,
            temporary_path=temporary_path,
            final_path=final_path,
            settings=settings,
            document_id=document_id,
        )
        raise
    finally:
        if object_storage:
            _unlink_staging_file(temporary_path, document_id)

    return StagedDocument(
        document_id=document_id,
        original_filename=original_filename,
        content_type=_SIGNATURES[extension],
        file_size=total_size,
        sha256=digest.hexdigest(),
        storage_path=storage_path,
    )


def remove_staged_documents(
    documents: list[StagedDocument],
    settings: Settings,
) -> list[str]:
    failed_document_ids: list[str] = []
    for document in documents:
        try:
            if settings.object_storage_backend == "s3":
                delete_object(settings, document.storage_path)
            else:
                root = settings.upload_dir.resolve()
                path = (root / document.storage_path).resolve()
                if root not in path.parents:
                    raise ValueError(
                        "Staged document path is outside the upload directory"
                    )
                path.unlink(missing_ok=True)
        except (ObjectStorageError, OSError, ValueError) as error:
            failed_document_ids.append(document.document_id)
            logger.error(
                "staged_object_cleanup_failed",
                extra={
                    "document_id": document.document_id,
                    "error_type": type(error).__name__,
                },
            )
    return failed_document_ids


async def remove_staged_documents_async(
    documents: list[StagedDocument],
    settings: Settings,
) -> list[str]:
    return await asyncio.to_thread(remove_staged_documents, documents, settings)


def inspect_claim_persistence(
    session: Session,
    claim_id: str,
    job_id: str,
    documents: list[StagedDocument],
) -> Literal["committed", "absent", "incomplete"]:
    """Classify a possibly ambiguous claim/job/document commit outcome."""
    session.expire_all()
    expected_document_ids = {document.document_id for document in documents}
    claim = session.get(Claim, claim_id)
    job = session.get(ProcessingJob, job_id)
    persisted_documents = list(
        session.execute(
            select(Document.id, Document.claim_id).where(
                Document.id.in_(expected_document_ids)
            )
        )
    )
    if (
        claim is not None
        and job is not None
        and job.claim_id == claim_id
        and {
            document_id
            for document_id, document_claim_id in persisted_documents
            if document_claim_id == claim_id
        }
        == expected_document_ids
    ):
        return "committed"
    if claim is None and job is None and not persisted_documents:
        return "absent"
    return "incomplete"

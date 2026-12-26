"""Validated, generated-path storage for uploaded claim documents."""

import hashlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from uuid import uuid4

from fastapi import UploadFile

from backend.app.core.config import Settings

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


@dataclass(frozen=True)
class StagedDocument:
    document_id: str
    original_filename: str
    content_type: str
    file_size: int
    sha256: str
    storage_path: str
    absolute_path: Path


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
    root = settings.upload_dir.resolve()
    claim_directory = root / claim_id
    claim_directory.mkdir(parents=True, exist_ok=True)

    temporary_path = claim_directory / f".{document_id}.upload"
    final_path = claim_directory / f"{document_id}{extension}"
    digest = hashlib.sha256()
    total_size = 0
    prefix = b""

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
        temporary_path.replace(final_path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        raise

    return StagedDocument(
        document_id=document_id,
        original_filename=original_filename,
        content_type=_SIGNATURES[extension],
        file_size=total_size,
        sha256=digest.hexdigest(),
        storage_path=final_path.relative_to(root).as_posix(),
        absolute_path=final_path,
    )


def remove_staged_documents(documents: list[StagedDocument]) -> None:
    for document in documents:
        document.absolute_path.unlink(missing_ok=True)

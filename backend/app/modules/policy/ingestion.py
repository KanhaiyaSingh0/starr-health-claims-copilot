"""Page-provenanced ingestion of policy wording PDFs."""

import hashlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path

import pymupdf
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.app.core.config import Settings
from backend.app.core.object_storage import (
    list_objects,
    policy_object_prefix,
    policy_source_reference,
    read_object_limited,
)
from backend.app.db.models import PolicyClause, PolicySource
from backend.app.modules.adjudication.models import Plan

logger = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_POLICY_DIR = PROJECT_ROOT / "data" / "challenge_dataset" / "policies"
MAX_POLICY_PDF_BYTES = 25 * 1024 * 1024

_PLAN_BY_POLICY_NAME = {
    "starr smart health": Plan.SMART.value,
    "starr family floater": Plan.FAMILY.value,
    "starr senior care": Plan.SENIOR.value,
}
_CLAUSE_PATTERN = re.compile(r"(?<![\w.])(?P<number>\d{1,2}\.\d{1,2})\s+")
_SECTION_PATTERN = re.compile(r"(?m)^\s*(?P<number>\d{1,2})\.\s+(?P<title>[^\r\n]+)")
_POLICY_IDENTIFIER_PATTERN = re.compile(r"\bUIN\s+([A-Z0-9]+)\b", re.IGNORECASE)


@dataclass(frozen=True)
class ExtractedPolicyClause:
    clause_number: str
    section_number: str
    section_heading: str | None
    heading: str | None
    page_number: int
    clause_text: str


@dataclass(frozen=True)
class PolicyIngestionReport:
    source_count: int
    clause_count: int
    warnings: tuple[str, ...]


def _clause_heading(clause_text: str, clause_number: str) -> str | None:
    body = clause_text[len(clause_number) :].strip()
    if not body:
        return None
    boundaries = [
        index
        for marker in (". ", ": ", " means ", " is ", " are ")
        if (index := body.casefold().find(marker)) > 0
    ]
    heading = body[: min(boundaries)] if boundaries else body
    return heading.strip(" .:;-")[:250] or None


def extract_policy_clauses(
    page_texts: list[str],
) -> tuple[list[ExtractedPolicyClause], list[str]]:
    """Split extracted PDF page text into exact clause text and page provenance."""
    clauses: list[ExtractedPolicyClause] = []
    warnings: list[str] = []
    for page_number, page_text in enumerate(page_texts, start=1):
        if not page_text.strip():
            warnings.append(f"Page {page_number} has no extractable text.")
            continue
        clause_matches = list(_CLAUSE_PATTERN.finditer(page_text))
        if not clause_matches:
            warnings.append(f"Page {page_number} contains no recognizable clause numbers.")
            continue
        sections = list(_SECTION_PATTERN.finditer(page_text))
        for index, match in enumerate(clause_matches):
            end = (
                clause_matches[index + 1].start()
                if index + 1 < len(clause_matches)
                else len(page_text)
            )
            clause_number = match.group("number")
            section_number = clause_number.split(".", 1)[0]
            section_boundaries = [
                candidate.start()
                for candidate in sections
                if match.start() < candidate.start() < end
                and candidate.group("number") != section_number
            ]
            if section_boundaries:
                end = min(end, *section_boundaries)
            section = next(
                (
                    candidate
                    for candidate in reversed(sections)
                    if candidate.start() < match.start()
                    and candidate.group("number") == section_number
                ),
                None,
            )
            clause_text = page_text[match.start() : end].strip()
            clauses.append(
                ExtractedPolicyClause(
                    clause_number=clause_number,
                    section_number=section_number,
                    section_heading=section.group("title").strip() if section else None,
                    heading=_clause_heading(clause_text, clause_number),
                    page_number=page_number,
                    clause_text=clause_text,
                )
            )
    return clauses, warnings


def _source_reference(path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return resolved.as_posix()


def resolve_policy_source_path(source_reference: str) -> Path:
    if source_reference.startswith("s3://"):
        raise ValueError("An object-storage policy source has no local path")
    reference = Path(source_reference)
    return reference.resolve() if reference.is_absolute() else (PROJECT_ROOT / reference).resolve()


def _read_policy_file(path: Path) -> bytes:
    with path.open("rb") as source:
        content = source.read(MAX_POLICY_PDF_BYTES + 1)
    if len(content) > MAX_POLICY_PDF_BYTES:
        raise ValueError("Policy PDF exceeds the configured 25 MiB size limit")
    return content


def read_policy_source_bytes(
    source_reference: str,
    settings: Settings | None = None,
) -> bytes:
    if source_reference.startswith("s3://"):
        if settings is None:
            raise ValueError("Settings are required to read an object-storage policy source")
        from backend.app.core.object_storage import (
            policy_key_from_reference,
        )

        return read_object_limited(
            settings,
            policy_key_from_reference(source_reference, settings),
            MAX_POLICY_PDF_BYTES,
        )
    return _read_policy_file(resolve_policy_source_path(source_reference))


def _policy_metadata(
    source_filename: str,
    page_texts: list[str],
) -> tuple[str, str | None, str | None]:
    text = "\n".join(page_texts)
    title = next(
        (
            match.group(1).strip()
            for match in re.finditer(r"(?m)^\s*([^:\r\n]+):\s*Policy Wording\s*$", text)
        ),
        Path(source_filename).stem.replace("_", " ").title(),
    )
    identifier_match = _POLICY_IDENTIFIER_PATTERN.search(text)
    identifier = identifier_match.group(1).upper() if identifier_match else None
    plan = _PLAN_BY_POLICY_NAME.get(title.casefold())
    return title, identifier, plan


def _ingest_policy_bytes(
    session: Session,
    *,
    source_filename: str,
    source_reference: str,
    file_bytes: bytes,
    available_source_filenames: set[str],
) -> tuple[int, int, list[str]]:
    digest = hashlib.sha256(file_bytes).hexdigest()
    existing = session.scalar(
        select(PolicySource).where(PolicySource.source_reference == source_reference)
    )
    if existing is not None and existing.sha256 == digest:
        return 1, len(existing.clauses), []

    page_texts: list[str] = []
    page_count = 0
    extraction_errors: list[str] = []
    try:
        with pymupdf.open(stream=file_bytes, filetype="pdf") as document:
            page_count = len(document)
            page_texts = [page.get_text("text") for page in document]
    except (pymupdf.FileDataError, OSError) as error:
        extraction_errors.append(
            f"PDF text extraction failed ({type(error).__name__})."
        )

    policy_name, policy_identifier, policy_plan = _policy_metadata(
        source_filename,
        page_texts,
    )
    clauses, parse_warnings = extract_policy_clauses(page_texts)
    source_warnings = [*extraction_errors, *parse_warnings]
    annexure_available = any(
        "annexure" in Path(filename).stem.casefold()
        and "ii" in Path(filename).stem.casefold()
        for filename in available_source_filenames
    )
    if (
        not annexure_available
        and re.search(r"\bAnnexure\s+II\b", "\n".join(page_texts), re.IGNORECASE)
    ):
        source_warnings.append(
            "Annexure II is referenced by this wording but was not included "
            "in the available policy source documents."
        )
    if not clauses and not source_warnings:
        source_warnings.append("No policy clauses could be extracted.")
    status = (
        "failed"
        if extraction_errors or not clauses
        else ("partial" if source_warnings else "ready")
    )

    if existing is None:
        source = PolicySource(
            policy_name=policy_name,
            policy_identifier=policy_identifier,
            policy_plan=policy_plan,
            source_filename=source_filename,
            source_reference=source_reference,
            sha256=digest,
            page_count=page_count,
            ingestion_status=status,
            ingestion_warnings=source_warnings,
        )
        session.add(source)
        session.flush()
    else:
        source = existing
        source.policy_name = policy_name
        source.policy_identifier = policy_identifier
        source.policy_plan = policy_plan
        source.source_filename = source_filename
        source.sha256 = digest
        source.page_count = page_count
        source.ingestion_status = status
        source.ingestion_warnings = source_warnings
        session.execute(
            delete(PolicyClause).where(PolicyClause.policy_source_id == source.id)
        )

    for clause in clauses:
        session.add(
            PolicyClause(
                policy_source_id=source.id,
                clause_number=clause.clause_number,
                section_number=clause.section_number,
                section_heading=clause.section_heading,
                heading=clause.heading,
                page_number=clause.page_number,
                clause_text=clause.clause_text,
            )
        )

    logger.info(
        "policy_source_ingested",
        extra={
            "source_reference": source_reference,
            "policy_identifier": policy_identifier,
            "policy_plan": policy_plan,
            "page_count": page_count,
            "clause_count": len(clauses),
            "status": status,
        },
    )
    if source_warnings:
        logger.warning(
            "policy_source_ingestion_warnings",
            extra={
                "source_reference": source_reference,
                "warnings": source_warnings,
            },
        )
    return 1, len(clauses), [
        f"{source_filename}: {warning}" for warning in source_warnings
    ]


def ingest_policy_directory(
    session: Session,
    policy_dir: Path = DEFAULT_POLICY_DIR,
) -> PolicyIngestionReport:
    """Ingest policy PDFs idempotently; never synthesize missing clause content."""
    warnings: list[str] = []
    if not policy_dir.is_dir():
        warning = "Policy source directory is unavailable."
        logger.warning("policy_source_directory_missing")
        return PolicyIngestionReport(0, 0, (warning,))

    source_count = 0
    clause_count = 0
    available_source_filenames = {
        path.name for path in policy_dir.glob("*.pdf")
    }
    for path in sorted(policy_dir.glob("*.pdf")):
        try:
            file_bytes = _read_policy_file(path)
        except OSError as error:
            warning = f"{path.name}: source file could not be read ({type(error).__name__})."
            warnings.append(warning)
            logger.warning("policy_source_read_failed", extra={"filename": path.name})
            continue

        count, clauses, source_warnings = _ingest_policy_bytes(
            session,
            source_filename=path.name,
            source_reference=_source_reference(path),
            file_bytes=file_bytes,
            available_source_filenames=available_source_filenames,
        )
        source_count += count
        clause_count += clauses
        warnings.extend(source_warnings)
        del file_bytes

    session.commit()
    return PolicyIngestionReport(source_count, clause_count, tuple(warnings))


def ingest_policy_sources(
    session: Session,
    settings: Settings,
) -> PolicyIngestionReport:
    """Ingest policies from the configured durable backend without fallback."""
    if settings.object_storage_backend == "local":
        return ingest_policy_directory(session, settings.policy_source_dir)

    keys = [
        key
        for key in list_objects(settings, policy_object_prefix(settings))
        if key.casefold().endswith(".pdf")
    ]
    if not keys:
        warning = "No policy PDFs were found in the configured object-storage prefix."
        logger.warning("policy_source_objects_missing")
        return PolicyIngestionReport(0, 0, (warning,))

    filenames = {Path(key).name for key in keys}
    source_count = 0
    clause_count = 0
    warnings: list[str] = []
    for key in keys:
        filename = Path(key).name
        file_bytes = read_object_limited(
            settings,
            key,
            MAX_POLICY_PDF_BYTES,
        )
        count, clauses, source_warnings = _ingest_policy_bytes(
            session,
            source_filename=filename,
            source_reference=policy_source_reference(settings, key),
            file_bytes=file_bytes,
            available_source_filenames=filenames,
        )
        source_count += count
        clause_count += clauses
        warnings.extend(source_warnings)
        del file_bytes

    session.commit()
    return PolicyIngestionReport(source_count, clause_count, tuple(warnings))

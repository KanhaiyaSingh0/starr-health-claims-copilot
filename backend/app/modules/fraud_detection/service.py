"""Persistence and orchestration for deterministic fraud findings."""

import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from backend.app.db.models import (
    Claim,
    Document,
    ExtractionResult,
    FraudFinding,
)
from backend.app.modules.fraud_detection.analyzer import (
    FindingDraft,
    analyze_claim,
    stable_evidence_key,
)

logger = logging.getLogger(__name__)


def _candidate_peer_document_ids(session: Session, claim: Claim) -> set[str]:
    documents = list(claim.documents)
    hashes = {document.sha256 for document in documents}
    candidate_ids: set[str] = set()
    if hashes:
        candidate_ids.update(
            session.scalars(
                select(Document.id).where(
                    Document.claim_id != claim.id,
                    Document.sha256.in_(hashes),
                )
            )
        )

    current_bill_numbers = {
        str(result.value).strip().casefold()
        for document in documents
        for result in document.extractions
        if result.field_name == "bill_number" and result.value is not None
    }
    if current_bill_numbers:
        candidate_ids.update(
            session.scalars(
                select(ExtractionResult.document_id)
                .join(Document, Document.id == ExtractionResult.document_id)
                .where(
                    Document.claim_id != claim.id,
                    ExtractionResult.field_name == "bill_number",
                )
            )
        )

    totals = {
        result.value
        for document in documents
        for result in document.extractions
        if result.field_name == "total_billed" and result.value is not None
    }
    if totals:
        candidate_ids.update(
            session.scalars(
                select(ExtractionResult.document_id)
                .join(Document, Document.id == ExtractionResult.document_id)
                .where(
                    Document.claim_id != claim.id,
                    ExtractionResult.field_name == "total_billed",
                    ExtractionResult.value.in_(list(totals)),
                )
            )
        )
    return candidate_ids


def _persist_finding(session: Session, finding: FindingDraft) -> None:
    evidence_key = stable_evidence_key(finding)
    existing_id = session.scalar(
        select(FraudFinding.id).where(
            FraudFinding.claim_id == finding.claim_id,
            FraudFinding.evidence_key == evidence_key,
        )
    )
    if existing_id is not None:
        return
    session.add(
        FraudFinding(
            claim_id=finding.claim_id,
            fraud_flag=finding.fraud_flag,
            severity=finding.severity,
            explanation=finding.explanation,
            document_references=finding.document_references,
            extracted_values=finding.extracted_values,
            confidence=max(0.0, min(finding.confidence, 1.0)),
            evidence_key=evidence_key,
            review_status="pending",
        )
    )


def analyze_and_persist_claim(session: Session, claim_id: str) -> list[FindingDraft]:
    """Analyze extracted evidence and idempotently persist current/cross-claim findings."""
    claim = session.scalar(
        select(Claim)
        .where(Claim.id == claim_id)
        .options(
            selectinload(Claim.documents).selectinload(Document.extractions),
            selectinload(Claim.documents).selectinload(Document.pages),
        )
    )
    if claim is None:
        raise ValueError(f"Cannot analyze missing claim {claim_id}")

    peer_ids = _candidate_peer_document_ids(session, claim)
    peer_documents = list(
        session.scalars(
            select(Document)
            .where(Document.id.in_(peer_ids))
            .options(
                selectinload(Document.extractions),
                selectinload(Document.pages),
            )
        )
    ) if peer_ids else []
    findings = analyze_claim(claim, peer_documents)

    findings_by_claim: dict[str, list[FindingDraft]] = {}
    for finding in findings:
        findings_by_claim.setdefault(finding.claim_id, []).append(finding)
    for finding_claim_id, claim_findings in findings_by_claim.items():
        if finding_claim_id != claim_id and session.get(Claim, finding_claim_id) is None:
            logger.warning(
                "fraud_finding_peer_claim_missing",
                extra={"claim_id": claim_id, "peer_claim_id": finding_claim_id},
            )
            continue
        for finding in claim_findings:
            _persist_finding(session, finding)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        for finding in findings:
            _persist_finding(session, finding)
        session.commit()
    logger.info(
        "claim_fraud_analysis_completed",
        extra={"claim_id": claim_id, "finding_count": len(findings)},
    )
    return findings

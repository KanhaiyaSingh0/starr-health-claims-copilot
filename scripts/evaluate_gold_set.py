"""Evaluate only gold claims with complete, independently sourced rule inputs."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from backend.app.modules.adjudication.engine import adjudicate
from backend.app.modules.adjudication.models import AdjudicationInput

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "data" / "challenge_dataset"


def _date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _evaluate_record(
    gold: dict[str, Any],
    policy_index: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    claim_input = AdjudicationInput(
        policy_plan=None,
        admission_date=_date(gold.get("admission_date")),
        discharge_date=_date(gold.get("discharge_date")),
        discharge_summary_text=None,
        diagnosis=gold.get("diagnosis"),
        line_items=(),
        gross_amount=Decimal(str(gold["total_billed"]))
        if gold.get("total_billed") is not None
        else None,
        policy_start_date=None,
        continuous_coverage=None,
        continuous_coverage_start_date=None,
        illness_onset_date=None,
        is_accident=None,
        age_at_admission=None,
        sum_insured=None,
        available_sum_insured=None,
        room_type=None,
        room_days=None,
        cataract_eye_count=None,
        daycare_procedure_covered=None,
        network_status=None,
        cosmetic_treatment=None,
        self_inflicted_injury=None,
        treatment_outside_india=None,
        documents_consistent=None,
    )
    result = adjudicate(claim_input)
    return {
        "claim_id": gold["claim_id"],
        "policy_number": policy_index.get(gold["claim_id"], {}).get("policy_number"),
        "gold_decision": gold["decision"],
        "gold_payable_amount": gold["payable_amount"],
        "engine_decision": result.decision.value,
        "engine_payable_amount": (
            str(result.payable_amount) if result.payable_amount is not None else None
        ),
        "payable_amount_error": None,
        "review_reasons": list(result.review_reasons),
        "scored": result.decision.value != "query" and result.payable_amount is not None,
    }


def evaluate() -> dict[str, Any]:
    gold_rows = json.loads((DATASET / "gold_set_20.json").read_text(encoding="utf-8"))
    index_rows = json.loads((DATASET / "claims_index.json").read_text(encoding="utf-8"))
    policy_index = {row["claim_id"]: row for row in index_rows}
    per_claim = [_evaluate_record(row, policy_index) for row in gold_rows]
    scored = [row for row in per_claim if row["scored"]]

    amount_errors = [
        abs(Decimal(row["engine_payable_amount"]) - Decimal(str(row["gold_payable_amount"])))
        for row in scored
    ]
    exact_matches = sum(error == 0 for error in amount_errors)
    correct_decisions = sum(
        row["engine_decision"] == row["gold_decision"] for row in scored
    )
    count = len(scored)

    return {
        "gold_set": "data/challenge_dataset/gold_set_20.json",
        "claim_count": len(gold_rows),
        "gold_decision_counts": {
            decision: sum(row["decision"] == decision for row in gold_rows)
            for decision in sorted({row["decision"] for row in gold_rows})
        },
        "gold_consistency_checks": {
            "payable_above_total_billed": [
                row["claim_id"]
                for row in gold_rows
                if row["payable_amount"] > row["total_billed"]
            ],
            "query_decisions_with_positive_payable": [
                {
                    "claim_id": row["claim_id"],
                    "payable_amount": row["payable_amount"],
                    "reason": row["reason"],
                }
                for row in gold_rows
                if row["decision"] == "query" and row["payable_amount"] > 0
            ],
        },
        "scored_claim_count": count,
        "unscored_claim_count": len(gold_rows) - count,
        "metrics": {
            "payable_amount_error_per_scored_claim": [
                str(error) for error in amount_errors
            ],
            "mean_absolute_error": (
                str(sum(amount_errors, Decimal("0")) / count) if count else None
            ),
            "decision_accuracy": (
                correct_decisions / count if count else None
            ),
            "exact_payable_amount_matches": exact_matches if count else None,
        },
        "per_claim": per_claim,
        "limitations": [
            "The supplied gold set and claims index do not map policy_number to a policy plan.",
            "They do not provide policy start date, illness onset/accident status, age, sum insured balance, "
            "room/line-item categories, network status, exclusion screening, cataract eye count, "
            "day-care Annexure II confirmation, or document-integrity assessment.",
            "Claims documents are scanned/photographed; OCR-derived rule inputs have not been independently "
            "validated and are not substituted for missing core-system facts.",
            "No claim is scored unless every mandatory deterministic-rule input is independently available. "
            "Unscored claims are not counted as incorrect predictions.",
        ],
    }


def main() -> None:
    print(json.dumps(evaluate(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

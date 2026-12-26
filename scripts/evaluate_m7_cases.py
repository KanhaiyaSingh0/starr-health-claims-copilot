"""Reproducible before/after M7 comparisons on synthetic complete inputs."""

import json
from datetime import date
from decimal import Decimal
from typing import Any

from backend.app.modules.adjudication.engine import adjudicate
from backend.app.modules.adjudication.models import (
    AdjudicationInput,
    BillLineItem,
    LineCategory,
    Plan,
    RoomType,
    RuleVersion,
)


def _case(
    *,
    plan: Plan,
    admission: date,
    discharge: date,
    summary: str,
    network: bool,
    items: tuple[BillLineItem, ...],
    room_type: RoomType | None = None,
    room_days: int | None = None,
    age: int = 50,
    sum_insured: Decimal = Decimal("500000"),
) -> AdjudicationInput:
    return AdjudicationInput(
        policy_plan=plan,
        admission_date=admission,
        discharge_date=discharge,
        discharge_summary_text=summary,
        diagnosis="acute infection",
        line_items=items,
        gross_amount=sum((item.amount for item in items), Decimal("0")),
        policy_start_date=date(2025, 1, 1),
        continuous_coverage=True,
        continuous_coverage_start_date=None,
        illness_onset_date=admission,
        is_accident=False,
        age_at_admission=age,
        sum_insured=sum_insured,
        available_sum_insured=Decimal("1000000"),
        room_type=room_type,
        room_days=room_days,
        cataract_eye_count=None,
        daycare_procedure_covered=True,
        network_status=network,
        cosmetic_treatment=False,
        self_inflicted_injury=False,
        treatment_outside_india=False,
        documents_consistent=True,
    )


_DAYCARE_LINES = (
    BillLineItem("Room", LineCategory.ROOM_RENT, Decimal("12000")),
    BillLineItem("Nursing", LineCategory.NURSING, Decimal("10000")),
    BillLineItem("Pharmacy", LineCategory.PHARMACY, Decimal("10000")),
)

CASES: tuple[tuple[str, AdjudicationInput], ...] = (
    (
        "day-care, network hospital",
        _case(
            plan=Plan.FAMILY,
            admission=date(2027, 1, 1),
            discharge=date(2027, 1, 1),
            summary="Day care procedure",
            network=True,
            items=_DAYCARE_LINES,
            room_type=RoomType.NORMAL,
            room_days=1,
        ),
    ),
    (
        "day-care, non-network hospital",
        _case(
            plan=Plan.FAMILY,
            admission=date(2027, 1, 2),
            discharge=date(2027, 1, 2),
            summary="Day-care procedure",
            network=False,
            items=_DAYCARE_LINES,
            room_type=RoomType.NORMAL,
            room_days=1,
        ),
    ),
    (
        "inpatient, non-network hospital",
        _case(
            plan=Plan.SMART,
            admission=date(2027, 1, 2),
            discharge=date(2027, 1, 3),
            summary="Ordinary inpatient admission",
            network=False,
            items=(
                BillLineItem("Room", LineCategory.ROOM_RENT, Decimal("30000")),
                BillLineItem("Nursing", LineCategory.NURSING, Decimal("10000")),
                BillLineItem("Pharmacy", LineCategory.PHARMACY, Decimal("10000")),
            ),
            room_type=RoomType.NORMAL,
            room_days=1,
            age=61,
            sum_insured=Decimal("1000000"),
        ),
    ),
    (
        "senior plan with combined co-pay capped at 30%",
        _case(
            plan=Plan.SENIOR,
            admission=date(2027, 1, 3),
            discharge=date(2027, 1, 5),
            summary="Ordinary inpatient admission",
            network=False,
            items=(BillLineItem("Pharmacy", LineCategory.PHARMACY, Decimal("100000")),),
        ),
    ),
    (
        "pre-2027 admission retains legacy rules",
        _case(
            plan=Plan.FAMILY,
            admission=date(2026, 12, 31),
            discharge=date(2026, 12, 31),
            summary="Day care procedure",
            network=False,
            items=_DAYCARE_LINES,
            room_type=RoomType.NORMAL,
            room_days=1,
        ),
    ),
)


def _summary(result) -> dict[str, Any]:
    return {
        "claim_type": result.claim_type.value,
        "policy_version": result.policy_version.value if result.policy_version else None,
        "decision": result.decision.value,
        "gross_amount": str(result.gross_amount) if result.gross_amount is not None else None,
        "amount_after_deductions": (
            str(result.amount_after_deductions)
            if result.amount_after_deductions is not None
            else None
        ),
        "age_copay_percent": (
            str(result.age_copay_percent) if result.age_copay_percent is not None else None
        ),
        "network_copay_percent": (
            str(result.network_copay_percent)
            if result.network_copay_percent is not None
            else None
        ),
        "applied_copay_percent": (
            str(result.applied_copay_percent)
            if result.applied_copay_percent is not None
            else None
        ),
        "payable_amount": (
            str(result.payable_amount) if result.payable_amount is not None else None
        ),
    }


def evaluate() -> list[dict[str, Any]]:
    cases = []
    for name, claim_input in CASES:
        before = adjudicate(claim_input, rule_version_override=RuleVersion.LEGACY)
        after = adjudicate(claim_input)
        cases.append(
            {
                "case": name,
                "before_original_rules": _summary(before),
                "after_effective_date_rules": _summary(after),
            }
        )
    return cases


def main() -> None:
    print(json.dumps(evaluate(), indent=2))


if __name__ == "__main__":
    main()

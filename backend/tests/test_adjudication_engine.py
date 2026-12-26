"""Tests for policy-driven, Decimal-only adjudication."""

from datetime import date
from decimal import Decimal

import pytest

from backend.app.modules.adjudication.calculators.copay import (
    combined_copay,
    copay_amount,
    policy_age_copay,
)
from backend.app.modules.adjudication.calculators.non_payables import (
    is_non_payable,
)
from backend.app.modules.adjudication.calculators.room_rent import (
    calculate_room_rent,
    proportionate_deduction,
)
from backend.app.modules.adjudication.calculators.sub_limits import (
    cataract_allowed_amount,
)
from backend.app.modules.adjudication.calculators.waiting_period import (
    add_months,
    check_waiting_periods,
)
from backend.app.modules.adjudication.engine import adjudicate, classify_claim_type
from backend.app.modules.adjudication.models import (
    BillLineItem,
    ClaimType,
    Decision,
    LineCategory,
    Plan,
    RoomType,
    RuleVersion,
)
from backend.app.modules.adjudication.policy_rules import room_daily_limit
from backend.app.modules.adjudication.rule_versions import select_rule_version


@pytest.mark.parametrize(
    ("plan", "room_type", "sum_insured", "expected"),
    [
        (Plan.SMART, RoomType.NORMAL, "500000", "5000.00"),
        (Plan.SMART, RoomType.ICU, "500000", "10000.00"),
        (Plan.FAMILY, RoomType.NORMAL, "500000", "6000.00"),
        (Plan.FAMILY, RoomType.ICU, "500000", "12000.00"),
        (Plan.SENIOR, RoomType.NORMAL, "500000", "5000.00"),
        (Plan.SENIOR, RoomType.ICU, "500000", "10000.00"),
    ],
)
def test_room_rent_limits_from_each_policy(
    plan: Plan, room_type: RoomType, sum_insured: str, expected: str
) -> None:
    assert room_daily_limit(plan, room_type, Decimal(sum_insured)) == Decimal(expected)


def test_room_rent_cap_and_proportionate_deduction() -> None:
    result = calculate_room_rent(
        billed=Decimal("15000"),
        daily_limit=Decimal("6000"),
        room_days=2,
    )

    assert result.allowed == Decimal("12000.00")
    assert result.deduction == Decimal("3000.00")
    assert proportionate_deduction(
        Decimal("10000"), Decimal("12000"), Decimal("15000")
    ) == Decimal("2000.00")


@pytest.mark.parametrize(
    "category",
    [
        LineCategory.ADMISSION_KIT,
        LineCategory.TOILETRIES,
        LineCategory.ATTENDANT_CHARGES,
        LineCategory.DOCUMENTATION_CHARGES,
        LineCategory.GLOVES,
        LineCategory.ATTENDANT_DIET,
        LineCategory.TELEPHONE,
        LineCategory.COSMETIC_CHARGES,
    ],
)
def test_policy_section_5_1_non_payable_categories(category: LineCategory) -> None:
    item = BillLineItem("Policy listed item", category, Decimal("75.00"))

    assert is_non_payable(item)


def test_policy_non_payable_label_matches_without_category_guessing() -> None:
    item = BillLineItem("Telephone charges", LineCategory.OTHER, Decimal("15"))

    assert is_non_payable(item)
    assert not is_non_payable(
        BillLineItem("Miscellaneous charge", LineCategory.OTHER, Decimal("15"))
    )


def test_initial_waiting_period_and_accident_exception() -> None:
    excluded = check_waiting_periods(
        policy_start_date=date(2026, 1, 1),
        admission_date=date(2026, 1, 20),
        illness_onset_date=date(2026, 1, 30),
        is_accident=False,
        diagnosis="fever",
    )
    allowed_at_boundary = check_waiting_periods(
        policy_start_date=date(2026, 1, 1),
        admission_date=date(2026, 1, 31),
        illness_onset_date=date(2026, 1, 31),
        is_accident=False,
        diagnosis="fever",
    )
    accident = check_waiting_periods(
        policy_start_date=date(2026, 1, 1),
        admission_date=date(2026, 1, 2),
        illness_onset_date=None,
        is_accident=True,
        diagnosis="fracture",
    )

    assert excluded.excluded
    assert excluded.clause_reference == "§3.1"
    assert not allowed_at_boundary.excluded
    assert not accident.excluded


def test_specific_waiting_period_and_calendar_anniversary() -> None:
    assert add_months(date(2024, 2, 29), 24) == date(2026, 2, 28)
    before = check_waiting_periods(
        policy_start_date=date(2025, 1, 1),
        admission_date=date(2026, 12, 31),
        illness_onset_date=date(2026, 12, 1),
        is_accident=False,
        diagnosis="cataract",
    )
    on_boundary = check_waiting_periods(
        policy_start_date=date(2025, 1, 1),
        admission_date=date(2027, 1, 1),
        illness_onset_date=date(2026, 12, 1),
        is_accident=False,
        diagnosis="cataract",
    )

    assert before.excluded
    assert before.clause_reference == "§3.2"
    assert not on_boundary.excluded


@pytest.mark.parametrize(
    ("plan", "age", "expected"),
    [
        (Plan.SMART, 60, Decimal("0")),
        (Plan.SMART, 61, Decimal("10")),
        (Plan.SENIOR, 40, Decimal("20")),
        (Plan.FAMILY, 80, Decimal("0")),
    ],
)
def test_policy_age_copay(plan: Plan, age: int, expected: Decimal) -> None:
    assert policy_age_copay(plan, age) == expected


def test_network_copay_and_thirty_percent_cap() -> None:
    network_percent, combined = combined_copay(Decimal("20"), False, True)
    assert network_percent == Decimal("15")
    assert combined == Decimal("30")
    assert combined_copay(Decimal("10"), True, True) == (
        Decimal("0"),
        Decimal("10"),
    )
    assert combined_copay(Decimal("20"), False, False) == (
        Decimal("0"),
        Decimal("20"),
    )
    assert copay_amount(Decimal("50000"), Decimal("30")) == Decimal("15000.00")


def test_cataract_sub_limit_by_eye() -> None:
    assert cataract_allowed_amount(
        Decimal("90000"), Decimal("40000"), 2
    ) == Decimal("80000.00")
    assert cataract_allowed_amount(
        Decimal("20000"), Decimal("35000"), 1
    ) == Decimal("20000.00")


def test_available_sum_insured_caps_admissible_amount_before_copay(
    adjudication_input_factory,
) -> None:
    data = adjudication_input_factory(
        policy_plan=Plan.SENIOR,
        line_items=(
            BillLineItem("Pharmacy", LineCategory.PHARMACY, Decimal("100000")),
        ),
        gross_amount=Decimal("100000"),
        available_sum_insured=Decimal("50000"),
        network_status=True,
    )
    result = adjudicate(data)

    assert result.amount_after_deductions == Decimal("50000.00")
    assert result.copay_amount == Decimal("10000.00")
    assert result.payable_amount == Decimal("40000.00")
    assert any(item.applied_rule == "available_sum_insured_limit" for item in result.calculations)


def test_gross_amount_must_match_itemized_bill(adjudication_input_factory) -> None:
    result = adjudicate(
        adjudication_input_factory(gross_amount=Decimal("12000"))
    )

    assert result.decision is Decision.QUERY
    assert result.payable_amount is None
    assert any("does not match line-item total" in reason for reason in result.review_reasons)


def test_itemized_total_can_supply_gross_amount(adjudication_input_factory) -> None:
    result = adjudicate(adjudication_input_factory(gross_amount=None))

    assert result.decision is Decision.APPROVE
    assert result.gross_amount == Decimal("10000.00")
    assert result.payable_amount == Decimal("10000.00")


def test_effective_date_boundary() -> None:
    assert select_rule_version(date(2026, 12, 31)) is RuleVersion.LEGACY
    assert select_rule_version(date(2027, 1, 1)) is RuleVersion.M7_2027


@pytest.mark.parametrize(
    ("summary", "admission", "discharge", "expected"),
    [
        ("Patient attended DAY CARE", date(2027, 1, 1), date(2027, 1, 2), ClaimType.DAYCARE),
        ("Day-care procedure", date(2027, 1, 1), date(2027, 1, 2), ClaimType.DAYCARE),
        ("No special wording", date(2027, 1, 1), date(2027, 1, 1), ClaimType.DAYCARE),
        ("Ordinary inpatient", date(2027, 1, 1), date(2027, 1, 2), ClaimType.INPATIENT),
        ("", date(2027, 1, 1), None, ClaimType.UNKNOWN),
    ],
)
def test_claim_type_classification(
    adjudication_input_factory,
    summary: str,
    admission: date,
    discharge: date | None,
    expected: ClaimType,
) -> None:
    data = adjudication_input_factory(
        discharge_summary_text=summary,
        admission_date=admission,
        discharge_date=discharge,
    )

    assert classify_claim_type(data) is expected


def test_daycare_skips_room_and_proportionate_deductions_only_in_2027(
    adjudication_input_factory,
) -> None:
    items = (
        BillLineItem("Room", LineCategory.ROOM_RENT, Decimal("12000")),
        BillLineItem("Nursing", LineCategory.NURSING, Decimal("10000")),
        BillLineItem("Pharmacy", LineCategory.PHARMACY, Decimal("10000")),
    )
    data = adjudication_input_factory(
        policy_plan=Plan.FAMILY,
        line_items=items,
        gross_amount=Decimal("32000"),
        room_type=RoomType.NORMAL,
        room_days=1,
        daycare_procedure_covered=True,
    )

    legacy = adjudicate(data, rule_version_override=RuleVersion.LEGACY)
    current = adjudicate(data)

    assert legacy.claim_type is ClaimType.DAYCARE
    assert legacy.policy_version is RuleVersion.LEGACY
    assert legacy.payable_amount == Decimal("21000.00")
    assert current.policy_version is RuleVersion.M7_2027
    assert current.payable_amount == Decimal("32000.00")
    assert any(item.applied_rule == "m7_daycare_room_rent_exemption" for item in current.calculations)
    assert any(item.applied_rule == "m7_daycare_proportionate_deduction_exemption" for item in current.calculations)


def test_daycare_keeps_nonpayables_and_copay(adjudication_input_factory) -> None:
    data = adjudication_input_factory(
        policy_plan=Plan.SENIOR,
        line_items=(
            BillLineItem("Room", LineCategory.ROOM_RENT, Decimal("5000")),
            BillLineItem("Nursing", LineCategory.NURSING, Decimal("5000")),
            BillLineItem("Pharmacy", LineCategory.PHARMACY, Decimal("8000")),
            BillLineItem("Toiletries", LineCategory.TOILETRIES, Decimal("2000")),
        ),
        gross_amount=Decimal("20000"),
        room_type=RoomType.NORMAL,
        room_days=1,
        network_status=True,
        daycare_procedure_covered=True,
    )
    result = adjudicate(data)

    assert result.payable_amount == Decimal("14400.00")
    assert result.applied_copay_percent == Decimal("20")
    assert sum(
        (item.deduction_amount for item in result.calculations if item.applied_rule == "non_payable_item"),
        Decimal("0"),
    ) == Decimal("2000.00")


def test_non_network_copay_applies_after_deductions_and_is_capped(adjudication_input_factory) -> None:
    data = adjudication_input_factory(
        policy_plan=Plan.SENIOR,
        admission_date=date(2027, 1, 1),
        discharge_date=date(2027, 1, 3),
        discharge_summary_text="Ordinary inpatient",
        diagnosis="infection",
        line_items=(
            BillLineItem("Pharmacy", LineCategory.PHARMACY, Decimal("50000")),
        ),
        gross_amount=Decimal("50000"),
        network_status=False,
    )
    result = adjudicate(data)

    assert result.claim_type is ClaimType.INPATIENT
    assert result.age_copay_percent == Decimal("20")
    assert result.network_copay_percent == Decimal("15")
    assert result.applied_copay_percent == Decimal("30")
    assert result.copay_amount == Decimal("15000.00")
    assert result.payable_amount == Decimal("35000.00")


def test_old_admission_does_not_receive_new_network_copay(adjudication_input_factory) -> None:
    data = adjudication_input_factory(
        policy_plan=Plan.SENIOR,
        admission_date=date(2026, 12, 31),
        discharge_date=date(2027, 1, 2),
        discharge_summary_text="Ordinary inpatient",
        network_status=False,
        line_items=(
            BillLineItem("Pharmacy", LineCategory.PHARMACY, Decimal("50000")),
        ),
        gross_amount=Decimal("50000"),
    )
    result = adjudicate(data)

    assert result.policy_version is RuleVersion.LEGACY
    assert result.network_copay_percent == Decimal("0")
    assert result.applied_copay_percent == Decimal("20")
    assert result.payable_amount == Decimal("40000.00")


def test_pre_2027_daycare_retains_room_and_proportion_deductions(adjudication_input_factory) -> None:
    data = adjudication_input_factory(
        policy_plan=Plan.FAMILY,
        admission_date=date(2026, 12, 31),
        discharge_date=date(2026, 12, 31),
        line_items=(
            BillLineItem("Room", LineCategory.ROOM_RENT, Decimal("12000")),
            BillLineItem("Nursing", LineCategory.NURSING, Decimal("10000")),
            BillLineItem("Pharmacy", LineCategory.PHARMACY, Decimal("10000")),
        ),
        gross_amount=Decimal("32000"),
        room_type=RoomType.NORMAL,
        room_days=1,
    )

    result = adjudicate(data)

    assert result.claim_type is ClaimType.DAYCARE
    assert result.policy_version is RuleVersion.LEGACY
    assert result.payable_amount == Decimal("21000.00")


def test_missing_rule_inputs_return_query_without_payable(adjudication_input_factory) -> None:
    data = adjudication_input_factory(
        network_status=None,
        daycare_procedure_covered=None,
    )
    result = adjudicate(data)

    assert result.decision is Decision.QUERY
    assert result.payable_amount is None
    assert result.policy_version is RuleVersion.M7_2027
    assert any("network_status" in reason for reason in result.review_reasons)
    assert any("Annexure II" in reason for reason in result.review_reasons)


def test_unknown_claim_type_returns_review(adjudication_input_factory) -> None:
    data = adjudication_input_factory(
        discharge_summary_text=None,
        admission_date=date(2027, 1, 1),
        discharge_date=None,
    )
    result = adjudicate(data)

    assert result.claim_type is ClaimType.UNKNOWN
    assert result.decision is Decision.QUERY
    assert result.payable_amount is None


@pytest.mark.parametrize(
    ("flag", "expected_clause"),
    [
        ("cosmetic_treatment", "§5.2"),
        ("self_inflicted_injury", "§5.2"),
        ("treatment_outside_india", "§5.2"),
    ],
)
def test_section_5_2_exclusions(flag, expected_clause, adjudication_input_factory) -> None:
    result = adjudicate(adjudication_input_factory(**{flag: True}))

    assert result.decision is Decision.REJECT
    assert result.payable_amount == Decimal("0.00")
    assert any(item.policy_clause_ref == expected_clause for item in result.calculations)


def test_document_integrity_concern_returns_query(adjudication_input_factory) -> None:
    result = adjudicate(adjudication_input_factory(documents_consistent=False))

    assert result.decision is Decision.QUERY
    assert result.payable_amount is None
    assert any("§7.4" in reason for reason in result.review_reasons)


def test_cataract_sublimit_is_applied_after_eligibility_checks(adjudication_input_factory) -> None:
    data = adjudication_input_factory(
        policy_plan=Plan.FAMILY,
        diagnosis="Cataract",
        line_items=(
            BillLineItem("Cataract surgery", LineCategory.CATARACT, Decimal("50000")),
        ),
        gross_amount=Decimal("50000"),
        cataract_eye_count=1,
        admission_date=date(2027, 1, 1),
        discharge_date=date(2027, 1, 1),
        policy_start_date=date(2025, 1, 1),
    )
    result = adjudicate(data)

    assert result.decision is Decision.PARTIAL
    assert result.payable_amount == Decimal("35000.00")
    assert any(item.applied_rule == "cataract_per_eye_sub_limit" for item in result.calculations)


def test_cataract_limit_includes_all_assessed_charges_after_other_deductions(
    adjudication_input_factory,
) -> None:
    data = adjudication_input_factory(
        policy_plan=Plan.FAMILY,
        admission_date=date(2027, 1, 1),
        discharge_date=date(2027, 1, 2),
        discharge_summary_text="Inpatient admission",
        diagnosis="Cataract",
        line_items=(
            BillLineItem(
                "Room rent",
                LineCategory.ROOM_RENT,
                Decimal("12000"),
                cataract_related=False,
            ),
            BillLineItem(
                "Cataract procedure", LineCategory.CATARACT, Decimal("30000")
            ),
            BillLineItem(
                "Surgeon fee",
                LineCategory.SURGEON,
                Decimal("20000"),
                cataract_related=True,
            ),
            BillLineItem(
                "Cataract medication",
                LineCategory.PHARMACY,
                Decimal("5000"),
                cataract_related=True,
            ),
            BillLineItem(
                "Unrelated diagnostic", LineCategory.OTHER, Decimal("10000"),
                cataract_related=False,
            ),
        ),
        gross_amount=Decimal("77000"),
        cataract_eye_count=1,
        room_type=RoomType.NORMAL,
        room_days=1,
    )

    result = adjudicate(data)

    cataract_calculation = next(
        calculation
        for calculation in result.calculations
        if calculation.applied_rule == "cataract_per_eye_sub_limit"
    )
    assert cataract_calculation.original_amount == Decimal("45000.00")
    assert cataract_calculation.deduction_amount == Decimal("10000.00")
    assert result.payable_amount == Decimal("51000.00")


def test_cataract_claim_queries_when_a_bill_line_is_not_assessed(adjudication_input_factory) -> None:
    data = adjudication_input_factory(
        policy_plan=Plan.FAMILY,
        diagnosis="Cataract",
        line_items=(
            BillLineItem(
                "Cataract surgery", LineCategory.CATARACT, Decimal("30000")
            ),
            BillLineItem("Other charge", LineCategory.OTHER, Decimal("10000")),
        ),
        gross_amount=Decimal("40000"),
        cataract_eye_count=1,
    )

    result = adjudicate(data)

    assert result.decision is Decision.QUERY
    assert any(
        "cataract-related classification for every bill line" in reason
        for reason in result.review_reasons
    )


def test_specific_waiting_period_requires_verified_continuous_coverage(
    adjudication_input_factory,
) -> None:
    data = adjudication_input_factory(
        diagnosis="Cataract",
        line_items=(
            BillLineItem(
                "Cataract surgery", LineCategory.CATARACT, Decimal("30000")
            ),
        ),
        gross_amount=Decimal("30000"),
        cataract_eye_count=1,
        continuous_coverage=None,
    )

    unverified = adjudicate(data)
    interrupted_without_start = adjudicate(
        adjudication_input_factory(
            diagnosis="Cataract",
            line_items=data.line_items,
            gross_amount=data.gross_amount,
            cataract_eye_count=1,
            continuous_coverage=False,
            continuous_coverage_start_date=None,
        )
    )
    interrupted_with_start = adjudicate(
        adjudication_input_factory(
            diagnosis="Cataract",
            line_items=data.line_items,
            gross_amount=data.gross_amount,
            cataract_eye_count=1,
            continuous_coverage=False,
            continuous_coverage_start_date=date(2026, 12, 1),
        )
    )

    assert unverified.decision is Decision.QUERY
    assert interrupted_without_start.decision is Decision.QUERY
    assert interrupted_with_start.decision is Decision.REJECT
    assert interrupted_with_start.payable_amount == Decimal("0.00")


def test_money_rounding_uses_decimal_half_up() -> None:
    assert copay_amount(Decimal("0.05"), Decimal("10")) == Decimal("0.01")


def test_final_payable_includes_room_proportion_and_copay(adjudication_input_factory) -> None:
    data = adjudication_input_factory(
        policy_plan=Plan.SENIOR,
        admission_date=date(2027, 1, 1),
        discharge_date=date(2027, 1, 3),
        discharge_summary_text="Ordinary inpatient",
        line_items=(
            BillLineItem("Room", LineCategory.ROOM_RENT, Decimal("10000")),
            BillLineItem("Nursing", LineCategory.NURSING, Decimal("10000")),
            BillLineItem("Pharmacy", LineCategory.PHARMACY, Decimal("40000")),
        ),
        gross_amount=Decimal("60000"),
        room_type=RoomType.NORMAL,
        room_days=1,
        network_status=False,
    )
    result = adjudicate(data)

    assert result.amount_after_deductions == Decimal("50000.00")
    assert result.applied_copay_percent == Decimal("30")
    assert result.copay_amount == Decimal("15000.00")
    assert result.payable_amount == Decimal("35000.00")
    assert result.decision is Decision.PARTIAL
    assert "Inpatient" in result.reason

"""Deterministic policy calculation engine; no web or LLM dependencies."""

import re
from decimal import Decimal

from backend.app.modules.adjudication.calculators.copay import (
    combined_copay,
    copay_amount,
    policy_age_copay,
)
from backend.app.modules.adjudication.calculators.money import money
from backend.app.modules.adjudication.calculators.non_payables import (
    non_payable_amount,
)
from backend.app.modules.adjudication.calculators.room_rent import (
    calculate_room_rent,
    proportionate_deduction,
)
from backend.app.modules.adjudication.calculators.sub_limits import (
    cataract_allowed_amount,
)
from backend.app.modules.adjudication.calculators.waiting_period import (
    check_waiting_periods,
)
from backend.app.modules.adjudication.models import (
    AdjudicationInput,
    AdjudicationResult,
    Calculation,
    ClaimType,
    Decision,
    LineCategory,
    Plan,
    PolicyReference,
    RuleVersion,
)
from backend.app.modules.adjudication.policy_rules import (
    PLAN_RULES,
    ROOM_PROPORTION_CATEGORIES,
    SPECIFIC_WAITING_DIAGNOSES,
    room_daily_limit,
)
from backend.app.modules.adjudication.rule_versions import select_rule_version

ZERO = Decimal("0.00")
_DAYCARE_PATTERN = re.compile(r"\bday[\s-]+care\b", re.IGNORECASE)
_CATARACT_PATTERN = re.compile(r"\bcataract\b", re.IGNORECASE)

_POLICY_FILES = {
    Plan.SMART: "smart_policy_wording.pdf",
    Plan.FAMILY: "family_policy_wording.pdf",
    Plan.SENIOR: "senior_policy_wording.pdf",
}


def classify_claim_type(data: AdjudicationInput) -> ClaimType:
    if data.discharge_summary_text and _DAYCARE_PATTERN.search(
        data.discharge_summary_text
    ):
        return ClaimType.DAYCARE
    if (
        data.admission_date is not None
        and data.discharge_date is not None
        and data.admission_date == data.discharge_date
    ):
        return ClaimType.DAYCARE
    if data.admission_date is not None and data.discharge_date is not None:
        return ClaimType.INPATIENT
    return ClaimType.UNKNOWN


def _policy_reference(
    plan: Plan,
    clause: str,
) -> PolicyReference:
    rules = PLAN_RULES[plan]
    return PolicyReference(
        reference_id=f"{plan.value}:{clause}",
        policy_name=rules.policy_name,
        clause=clause,
        source_page=1,
        source=f"{_POLICY_FILES[plan]}#page=1",
    )


def _m7_reference(clause: str, description: str) -> PolicyReference:
    return PolicyReference(
        reference_id=f"m7:{clause}",
        policy_name="Challenge M7 change request",
        clause=clause,
        source_page=None,
        source=description,
    )


def _calculation(
    original: Decimal,
    deduction: Decimal,
    applied_rule: str,
    clause: str,
    explanation: str,
) -> Calculation:
    rounded_original = money(original)
    rounded_deduction = money(deduction)
    return Calculation(
        original_amount=rounded_original,
        deduction_amount=rounded_deduction,
        remaining_amount=money(rounded_original - rounded_deduction),
        applied_rule=applied_rule,
        policy_clause_ref=clause,
        explanation=explanation,
    )


def _allocate_deduction(
    remaining_by_line: list[Decimal],
    line_indexes: list[int],
    deduction: Decimal,
) -> None:
    """Allocate an aggregate deduction proportionally while reconciling to paise."""
    total = money(sum((remaining_by_line[index] for index in line_indexes), ZERO))
    outstanding = money(deduction)
    if not total or not outstanding:
        return

    ordered = sorted(line_indexes, key=lambda index: remaining_by_line[index])
    for index in ordered[:-1]:
        line_amount = remaining_by_line[index]
        share = min(line_amount, money(deduction * line_amount / total), outstanding)
        remaining_by_line[index] = money(line_amount - share)
        outstanding = money(outstanding - share)

    last_index = ordered[-1]
    last_share = min(remaining_by_line[last_index], outstanding)
    remaining_by_line[last_index] = money(
        remaining_by_line[last_index] - last_share
    )
    outstanding = money(outstanding - last_share)

    for index in reversed(ordered[:-1]):
        if not outstanding:
            break
        available = remaining_by_line[index]
        share = min(available, outstanding)
        remaining_by_line[index] = money(available - share)
        outstanding = money(outstanding - share)


def _query_result(
    data: AdjudicationInput,
    claim_type: ClaimType,
    version: RuleVersion | None,
    missing: list[str],
    gross: Decimal | None,
) -> AdjudicationResult:
    return AdjudicationResult(
        claim_type=claim_type,
        policy_version=version,
        policy_plan=data.policy_plan,
        gross_amount=money(gross) if gross is not None else None,
        calculations=(),
        amount_after_deductions=None,
        age_copay_percent=None,
        network_copay_percent=None,
        applied_copay_percent=None,
        copay_amount=None,
        payable_amount=None,
        decision=Decision.QUERY,
        reason=(
            f"Claim type: {claim_type.value}. Manual review is required because "
            "one or more rule inputs are unavailable."
        ),
        review_reasons=tuple(dict.fromkeys(missing)),
        clause_references=(),
    )


def _required_inputs(
    data: AdjudicationInput,
    claim_type: ClaimType,
    version: RuleVersion | None,
) -> list[str]:
    missing: list[str] = []
    for label, value in (
        ("policy_plan", data.policy_plan),
        ("admission_date", data.admission_date),
        ("discharge_date", data.discharge_date),
        ("first_policy_start_date", data.policy_start_date),
        ("diagnosis", data.diagnosis),
        (
            "gross_amount or itemized line-item total",
            data.gross_amount if data.gross_amount is not None else (data.line_items or None),
        ),
        ("line_items", data.line_items or None),
        ("is_accident", data.is_accident),
        ("cosmetic_treatment screening", data.cosmetic_treatment),
        ("self_inflicted_injury screening", data.self_inflicted_injury),
        ("treatment_outside_india screening", data.treatment_outside_india),
        ("document integrity assessment", data.documents_consistent),
    ):
        if value is None:
            missing.append(label)

    if data.is_accident is False and data.illness_onset_date is None:
        missing.append("illness_onset_date")
    if data.diagnosis and any(
        condition in data.diagnosis.casefold()
        for condition in SPECIFIC_WAITING_DIAGNOSES
    ):
        if data.continuous_coverage is None:
            missing.append("continuous coverage verification for specific waiting period")
        elif data.continuous_coverage is False and data.continuous_coverage_start_date is None:
            missing.append(
                "current continuous-coverage start date after policy lapse"
            )
        if (
            data.continuous_coverage_start_date is not None
            and data.policy_start_date is not None
            and data.continuous_coverage_start_date < data.policy_start_date
        ):
            missing.append(
                "current continuous-coverage start date before first policy start date"
            )
        if (
            data.continuous_coverage_start_date is not None
            and data.admission_date is not None
            and data.continuous_coverage_start_date > data.admission_date
        ):
            missing.append(
                "current continuous-coverage start date after admission date"
            )
    if data.policy_plan is not None and data.policy_plan is Plan.SMART:
        if data.age_at_admission is None:
            missing.append("age_at_admission for Smart co-pay")
        if data.sum_insured is None:
            missing.append("sum_insured for Smart room-rent limits")
    if data.available_sum_insured is None:
        missing.append("available_sum_insured from core system")
    if claim_type is ClaimType.UNKNOWN:
        missing.append("discharge summary or both admission and discharge dates")
    if data.admission_date and data.discharge_date:
        if data.discharge_date < data.admission_date:
            missing.append("discharge_date before admission_date")
    if data.admission_date and data.policy_start_date:
        if data.policy_start_date > data.admission_date:
            missing.append("policy start date after admission date")
    cataract_diagnosis = bool(data.diagnosis and _CATARACT_PATTERN.search(data.diagnosis))
    cataract_items_exist = any(
        item.cataract_related is True or item.category is LineCategory.CATARACT
        for item in data.line_items
    )
    if cataract_diagnosis:
        if data.cataract_eye_count is None:
            missing.append("cataract_eye_count")
        if not cataract_items_exist:
            missing.append("itemized cataract surgery charges, including all related costs")
        if any(
            item.cataract_related is None and item.category is not LineCategory.CATARACT
            for item in data.line_items
        ):
            missing.append("cataract-related classification for every bill line")
    if cataract_items_exist:
        if data.cataract_eye_count is None:
            missing.append("cataract_eye_count")
        if not cataract_diagnosis:
            missing.append("cataract diagnosis confirmation")

    room_items = [item for item in data.line_items if item.category is LineCategory.ROOM_RENT]
    if room_items:
        if data.room_type is None:
            missing.append("room_type")
        if data.room_days is None:
            missing.append("room_days")
        if data.policy_plan is Plan.SMART and data.sum_insured is None:
            missing.append("sum_insured for Smart room-rent limits")

    if claim_type is ClaimType.DAYCARE:
        if data.daycare_procedure_covered is None:
            missing.append("Annexure II day-care procedure coverage confirmation")
        elif data.daycare_procedure_covered is False:
            missing.append(
                "procedure is not verified as an Annexure II day-care procedure; "
                "admission duration must be reviewed"
            )
    if version is RuleVersion.M7_2027 and data.network_status is None:
        missing.append("network_status for 2027 non-network co-pay")

    if any(item.amount < 0 for item in data.line_items):
        missing.append("negative bill line amount")
    proportion_categories = {
        LineCategory(category) for category in ROOM_PROPORTION_CATEGORIES
    }
    if any(
        non_payable_amount(item) > ZERO
        and item.category in {LineCategory.ROOM_RENT, *proportion_categories}
        for item in data.line_items
    ):
        missing.append(
            "conflicting room/proportionate and non-payable bill-line classification"
        )
    if any(
        item.category is LineCategory.CATARACT and item.cataract_related is False
        for item in data.line_items
    ):
        missing.append("conflicting cataract bill-line classifications")
    if data.gross_amount is not None and data.gross_amount < 0:
        missing.append("negative gross amount")
    if data.age_at_admission is not None and not 0 <= data.age_at_admission <= 125:
        missing.append("age_at_admission outside supported range")
    if data.available_sum_insured is not None and data.available_sum_insured < 0:
        missing.append("negative available sum insured")
    if data.sum_insured is not None and data.sum_insured < 0:
        missing.append("negative sum insured")
    if data.room_days is not None and data.room_days < 1:
        missing.append("room_days must be at least one")
    if data.cataract_eye_count is not None and not 1 <= data.cataract_eye_count <= 2:
        missing.append("cataract_eye_count must be one or two")

    if data.line_items and data.gross_amount is not None:
        item_total = money(sum((item.amount for item in data.line_items), Decimal("0")))
        if item_total != money(data.gross_amount):
            missing.append(
                f"gross amount ({money(data.gross_amount)}) does not match line-item total ({item_total})"
            )
    return missing


def _admit_whole_claim(
    gross: Decimal,
    decision: Decision,
    reason: str,
    plan: Plan,
    clause: str,
    calculations: list[Calculation],
    references: dict[str, PolicyReference],
) -> tuple[Decimal, Decision, str]:
    calculations.append(
        _calculation(
            gross,
            gross,
            "whole_claim_not_payable",
            clause,
            reason,
        )
    )
    references[clause] = _policy_reference(plan, clause)
    return ZERO, decision, reason


def adjudicate(
    data: AdjudicationInput,
    *,
    rule_version_override: RuleVersion | None = None,
) -> AdjudicationResult:
    """Calculate a reproducible decision from explicit, structured claim facts."""
    claim_type = classify_claim_type(data)
    version = (
        rule_version_override
        if rule_version_override is not None
        else (
            select_rule_version(data.admission_date)
            if data.admission_date is not None
            else None
        )
    )
    gross = (
        money(data.gross_amount)
        if data.gross_amount is not None
        else (
            money(sum((item.amount for item in data.line_items), Decimal("0")))
            if data.line_items
            else None
        )
    )
    missing = _required_inputs(data, claim_type, version)
    if missing:
        return _query_result(data, claim_type, version, missing, gross)

    assert data.policy_plan is not None
    assert data.admission_date is not None
    assert data.discharge_date is not None
    assert data.policy_start_date is not None
    assert data.diagnosis is not None
    assert gross is not None
    assert data.available_sum_insured is not None
    assert data.is_accident is not None
    assert data.cosmetic_treatment is not None
    assert data.self_inflicted_injury is not None
    assert data.treatment_outside_india is not None
    assert data.documents_consistent is not None
    assert version is not None

    plan = data.policy_plan
    rules = PLAN_RULES[plan]
    calculations: list[Calculation] = [
        _calculation(
            item.amount,
            ZERO,
            "itemized_gross_charge",
            "§2.1",
            f"Reported {item.category.value} charge: {item.description}.",
        )
        for item in data.line_items
    ]
    references: dict[str, PolicyReference] = {
        "§2.1": _policy_reference(plan, "§2.1")
    }

    exclusion_reasons = [
        reason
        for condition, reason in (
            (data.cosmetic_treatment, "Cosmetic treatment is excluded."),
            (data.self_inflicted_injury, "Self-inflicted injury is excluded."),
            (data.treatment_outside_india, "Treatment outside India is excluded."),
        )
        if condition
    ]
    if exclusion_reasons:
        reason = " ".join(exclusion_reasons)
        amount_after, decision, final_reason = _admit_whole_claim(
            gross,
            Decision.REJECT,
            reason,
            plan,
            "§5.2",
            calculations,
            references,
        )
        return _result_without_copay(
            claim_type, version, plan, gross, calculations, amount_after,
            decision, final_reason, references
        )

    if not data.documents_consistent:
        return _query_result(
            data,
            claim_type,
            version,
            ["document integrity requires investigation under §7.4"],
            gross,
        )

    waiting = check_waiting_periods(
        policy_start_date=data.policy_start_date,
        specific_coverage_start_date=(
            data.continuous_coverage_start_date
            if data.continuous_coverage is False
            else None
        ),
        admission_date=data.admission_date,
        illness_onset_date=data.illness_onset_date,
        is_accident=data.is_accident,
        diagnosis=data.diagnosis,
    )
    if waiting.excluded:
        assert waiting.clause_reference is not None
        assert waiting.explanation is not None
        amount_after, decision, final_reason = _admit_whole_claim(
            gross,
            Decision.REJECT,
            waiting.explanation,
            plan,
            waiting.clause_reference,
            calculations,
            references,
        )
        return _result_without_copay(
            claim_type, version, plan, gross, calculations, amount_after,
            decision, final_reason, references
        )
    references["§3.1"] = _policy_reference(plan, "§3.1")
    references["§3.2"] = _policy_reference(plan, "§3.2")

    total_deductions = ZERO
    line_remaining = [money(item.amount) for item in data.line_items]
    for index, item in enumerate(data.line_items):
        deduction = non_payable_amount(item)
        if deduction:
            total_deductions += deduction
            line_remaining[index] = money(line_remaining[index] - deduction)
            calculations.append(
                _calculation(
                    item.amount,
                    deduction,
                    "non_payable_item",
                    "§5.1",
                    f"{item.description} is listed as a non-payable item.",
                )
            )
            references["§5.1"] = _policy_reference(plan, "§5.1")

    m7_daycare_exemption = (
        version is RuleVersion.M7_2027 and claim_type is ClaimType.DAYCARE
    )
    room_indexes = [
        index
        for index, item in enumerate(data.line_items)
        if item.category is LineCategory.ROOM_RENT
    ]
    room_items = [data.line_items[index] for index in room_indexes]
    billed_room = money(sum((item.amount for item in room_items), Decimal("0")))
    allowed_room = billed_room

    if room_items and m7_daycare_exemption:
        calculations.append(
            _calculation(
                billed_room,
                ZERO,
                "m7_daycare_room_rent_exemption",
                "M7.A",
                "2027 day-care claims are exempt from room-rent capping.",
            )
        )
        references["M7.A"] = _m7_reference(
            "M7.A", "Challenge M7 day-care exemption"
        )
    elif room_items:
        assert data.room_type is not None
        assert data.room_days is not None
        sum_insured = data.sum_insured or ZERO
        daily_limit = room_daily_limit(plan, data.room_type, sum_insured)
        room_result = calculate_room_rent(billed_room, daily_limit, data.room_days)
        allowed_room = room_result.allowed
        if room_result.deduction:
            total_deductions += room_result.deduction
            _allocate_deduction(line_remaining, room_indexes, room_result.deduction)
            calculations.append(
                _calculation(
                    billed_room,
                    room_result.deduction,
                    "room_rent_daily_cap",
                    "§4.1",
                    (
                        f"{rules.policy_name} allows {daily_limit} per {data.room_type.value} "
                        f"room day for {data.room_days} day(s)."
                    ),
                )
            )
            references["§4.1"] = _policy_reference(plan, "§4.1")

    proportion_indexes = [
        index
        for index, item in enumerate(data.line_items)
        if item.category.value in ROOM_PROPORTION_CATEGORIES
    ]
    if proportion_indexes and m7_daycare_exemption:
        proportion_total = money(
            sum((line_remaining[index] for index in proportion_indexes), ZERO)
        )
        calculations.append(
            _calculation(
                proportion_total,
                ZERO,
                "m7_daycare_proportionate_deduction_exemption",
                "M7.A",
                "2027 day-care claims are exempt from proportionate room-rent deductions.",
            )
        )
    elif proportion_indexes and billed_room > allowed_room:
        for index in proportion_indexes:
            item = data.line_items[index]
            amount_before_proportion = line_remaining[index]
            deduction = proportionate_deduction(
                amount_before_proportion, allowed_room, billed_room
            )
            if deduction:
                total_deductions += deduction
                line_remaining[index] = money(line_remaining[index] - deduction)
                calculations.append(
                    _calculation(
                        amount_before_proportion,
                        deduction,
                        "proportionate_room_rent_deduction",
                        "§4.2",
                        (
                            "The charge is reduced in the ratio of allowed room rent "
                            "to actual room rent."
                        ),
                    )
                )
                references["§4.2"] = _policy_reference(plan, "§4.2")

    if m7_daycare_exemption:
        references["M7.A"] = _m7_reference(
            "M7.A", "Challenge M7 day-care exemption"
        )

    cataract_indexes = [
        index
        for index, item in enumerate(data.line_items)
        if item.cataract_related is True or item.category is LineCategory.CATARACT
    ]
    cataract_diagnosis = bool(_CATARACT_PATTERN.search(data.diagnosis))
    if cataract_diagnosis or cataract_indexes:
        assert data.cataract_eye_count is not None
        cataract_billed = money(
            sum((line_remaining[index] for index in cataract_indexes), ZERO)
        )
        cataract_allowed = cataract_allowed_amount(
            cataract_billed,
            rules.cataract_limit_per_eye,
            data.cataract_eye_count,
        )
        cataract_deduction_remaining = money(cataract_billed - cataract_allowed)
        if cataract_deduction_remaining:
            total_deductions += cataract_deduction_remaining
            _allocate_deduction(
                line_remaining, cataract_indexes, cataract_deduction_remaining
            )
            calculations.append(
                _calculation(
                    cataract_billed,
                    cataract_deduction_remaining,
                    "cataract_per_eye_sub_limit",
                    "§4.3",
                    (
                        f"All identified cataract-related charges are limited to "
                        f"{rules.cataract_limit_per_eye} per eye for "
                        f"{data.cataract_eye_count} eye(s), after other deductions."
                    ),
                )
            )
        references["§4.3"] = _policy_reference(plan, "§4.3")

    amount_before_annual_limit = money(gross - total_deductions)
    amount_after_other_limits = min(
        amount_before_annual_limit,
        money(data.available_sum_insured),
    )
    annual_limit_deduction = money(
        amount_before_annual_limit - amount_after_other_limits
    )
    if annual_limit_deduction:
        calculations.append(
            _calculation(
                amount_before_annual_limit,
                annual_limit_deduction,
                "available_sum_insured_limit",
                "§1.3",
                "Payable benefits cannot exceed the verified remaining sum insured.",
            )
        )
        references["§1.3"] = _policy_reference(plan, "§1.3")

    age_copay_percent = policy_age_copay(
        plan,
        data.age_at_admission if data.age_at_admission is not None else 0,
    )
    apply_m7_network = version is RuleVersion.M7_2027
    network_percent, applied_copay_percent = combined_copay(
        age_copay_percent,
        data.network_status,
        apply_m7_network,
    )
    if age_copay_percent:
        references["§6.1"] = _policy_reference(plan, "§6.1")
    if network_percent:
        references["M7.B"] = _m7_reference(
            "M7.B", "Challenge M7 non-network hospital co-pay"
        )
    if applied_copay_percent > Decimal("30") and apply_m7_network:
        references["M7.B"] = _m7_reference(
            "M7.B", "Challenge M7 30% combined co-pay ceiling"
        )

    copay = copay_amount(amount_after_other_limits, applied_copay_percent)
    payable = money(amount_after_other_limits - copay)
    calculations.append(
        _calculation(
            amount_after_other_limits,
            copay,
            "combined_age_and_network_copay",
            "§6.1" if not network_percent else "§6.1 + M7.B",
            (
                f"Age/policy co-pay {age_copay_percent}% plus network co-pay "
                f"{network_percent}%; applied combined rate {applied_copay_percent}%."
            ),
        )
    )

    if payable == 0:
        decision = Decision.REJECT
    elif payable < gross:
        decision = Decision.PARTIAL
    else:
        decision = Decision.APPROVE

    claim_label = claim_type.value
    reason = (
        f"{claim_label.capitalize()} claim evaluated under the {version.value} rules. "
        f"Payable amount is {payable} after documented policy deductions and co-pay."
    )
    return AdjudicationResult(
        claim_type=claim_type,
        policy_version=version,
        policy_plan=plan,
        gross_amount=gross,
        calculations=tuple(calculations),
        amount_after_deductions=amount_after_other_limits,
        age_copay_percent=age_copay_percent,
        network_copay_percent=network_percent,
        applied_copay_percent=applied_copay_percent,
        copay_amount=copay,
        payable_amount=payable,
        decision=decision,
        reason=reason,
        clause_references=tuple(references.values()),
    )


def _result_without_copay(
    claim_type: ClaimType,
    version: RuleVersion,
    plan: Plan,
    gross: Decimal,
    calculations: list[Calculation],
    amount_after: Decimal,
    decision: Decision,
    reason: str,
    references: dict[str, PolicyReference],
) -> AdjudicationResult:
    return AdjudicationResult(
        claim_type=claim_type,
        policy_version=version,
        policy_plan=plan,
        gross_amount=gross,
        calculations=tuple(calculations),
        amount_after_deductions=amount_after,
        age_copay_percent=ZERO,
        network_copay_percent=ZERO,
        applied_copay_percent=ZERO,
        copay_amount=ZERO,
        payable_amount=ZERO,
        decision=decision,
        reason=f"{claim_type.value.capitalize()} claim: {reason}",
        clause_references=tuple(references.values()),
    )

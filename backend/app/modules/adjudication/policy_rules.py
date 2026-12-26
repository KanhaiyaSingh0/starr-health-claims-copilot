"""Verified constants transcribed from the supplied one-page policy wordings."""

from dataclasses import dataclass
from decimal import Decimal

from backend.app.modules.adjudication.models import Plan, RoomType


@dataclass(frozen=True)
class PlanRules:
    policy_name: str
    normal_room_fixed_limit: Decimal | None
    icu_room_fixed_limit: Decimal | None
    normal_room_sum_insured_percent: Decimal | None
    icu_room_sum_insured_percent: Decimal | None
    cataract_limit_per_eye: Decimal
    fixed_copay_percent: Decimal
    smart_age_threshold: int | None
    smart_age_copay_percent: Decimal


PLAN_RULES: dict[Plan, PlanRules] = {
    Plan.SMART: PlanRules(
        policy_name="Starr Smart Health",
        normal_room_fixed_limit=None,
        icu_room_fixed_limit=None,
        normal_room_sum_insured_percent=Decimal("0.01"),
        icu_room_sum_insured_percent=Decimal("0.02"),
        cataract_limit_per_eye=Decimal("40000.00"),
        fixed_copay_percent=Decimal("0"),
        smart_age_threshold=61,
        smart_age_copay_percent=Decimal("10"),
    ),
    Plan.FAMILY: PlanRules(
        policy_name="Starr Family Floater",
        normal_room_fixed_limit=Decimal("6000.00"),
        icu_room_fixed_limit=Decimal("12000.00"),
        normal_room_sum_insured_percent=None,
        icu_room_sum_insured_percent=None,
        cataract_limit_per_eye=Decimal("35000.00"),
        fixed_copay_percent=Decimal("0"),
        smart_age_threshold=None,
        smart_age_copay_percent=Decimal("0"),
    ),
    Plan.SENIOR: PlanRules(
        policy_name="Starr Senior Care",
        normal_room_fixed_limit=Decimal("5000.00"),
        icu_room_fixed_limit=Decimal("10000.00"),
        normal_room_sum_insured_percent=None,
        icu_room_sum_insured_percent=None,
        cataract_limit_per_eye=Decimal("30000.00"),
        fixed_copay_percent=Decimal("20"),
        smart_age_threshold=None,
        smart_age_copay_percent=Decimal("0"),
    ),
}

ROOM_PROPORTION_CATEGORIES = frozenset(
    {
        "nursing",
        "doctor_visit",
        "surgeon",
        "anaesthetist",
        "operation_theatre",
    }
)

NON_PAYABLE_CATEGORIES = frozenset(
    {
        "admission_kit",
        "toiletries",
        "attendant_charges",
        "documentation_charges",
        "gloves",
        "attendant_diet",
        "telephone",
        "cosmetic_charges",
    }
)

NON_PAYABLE_LABELS = frozenset(
    {
        "admission kit",
        "toiletries",
        "attendant charges",
        "documentation charges",
        "gloves",
        "diet charges for attendant",
        "attendant diet",
        "telephone charges",
        "cosmetic charges",
    }
)

SPECIFIC_WAITING_DIAGNOSES = (
    "cataract",
    "inguinal hernia",
    "knee replacement",
    "hysterectomy",
    "kidney stone",
)


def room_daily_limit(
    plan: Plan,
    room_type: RoomType,
    sum_insured: Decimal,
) -> Decimal:
    rules = PLAN_RULES[plan]
    if room_type is RoomType.NORMAL:
        fixed = rules.normal_room_fixed_limit
        percentage = rules.normal_room_sum_insured_percent
    else:
        fixed = rules.icu_room_fixed_limit
        percentage = rules.icu_room_sum_insured_percent
    if fixed is not None:
        return fixed
    if percentage is None:
        raise ValueError(f"No room limit configured for {plan.value}/{room_type.value}")
    return sum_insured * percentage

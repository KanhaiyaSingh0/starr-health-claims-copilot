"""Policy co-pay and M7 network co-pay calculations."""

from decimal import Decimal

from backend.app.modules.adjudication.calculators.money import money
from backend.app.modules.adjudication.models import Plan
from backend.app.modules.adjudication.policy_rules import PLAN_RULES

MAX_COMBINED_COPAY_PERCENT = Decimal("30")
M7_NON_NETWORK_COPAY_PERCENT = Decimal("15")


def policy_age_copay(plan: Plan, age_at_admission: int) -> Decimal:
    rules = PLAN_RULES[plan]
    if plan is Plan.SMART:
        threshold = rules.smart_age_threshold
        return (
            rules.smart_age_copay_percent
            if threshold is not None and age_at_admission >= threshold
            else Decimal("0")
        )
    return rules.fixed_copay_percent


def combined_copay(
    age_copay_percent: Decimal,
    network_status: bool | None,
    apply_m7_network_rule: bool,
) -> tuple[Decimal, Decimal]:
    network_percent = (
        M7_NON_NETWORK_COPAY_PERCENT
        if apply_m7_network_rule and network_status is False
        else Decimal("0")
    )
    combined = age_copay_percent + network_percent
    applied = (
        min(combined, MAX_COMBINED_COPAY_PERCENT)
        if apply_m7_network_rule
        else combined
    )
    return network_percent, applied


def copay_amount(amount_after_deductions: Decimal, copay_percent: Decimal) -> Decimal:
    if amount_after_deductions < 0 or copay_percent < 0:
        raise ValueError("Co-pay inputs cannot be negative")
    return money(amount_after_deductions * copay_percent / Decimal("100"))

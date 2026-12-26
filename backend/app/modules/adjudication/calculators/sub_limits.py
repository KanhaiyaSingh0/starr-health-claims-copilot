"""Cataract per-eye sub-limit calculations."""

from decimal import Decimal

from backend.app.modules.adjudication.calculators.money import money


def cataract_allowed_amount(
    billed: Decimal,
    per_eye_limit: Decimal,
    eye_count: int,
) -> Decimal:
    if billed < 0 or per_eye_limit < 0 or eye_count < 1:
        raise ValueError("Cataract amount, per-eye limit, and eye count must be valid")
    return money(min(billed, per_eye_limit * eye_count))

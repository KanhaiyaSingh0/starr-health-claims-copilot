"""Decimal-only currency helpers."""

from decimal import Decimal, ROUND_HALF_UP

PAISE = Decimal("0.01")


def money(amount: Decimal) -> Decimal:
    return amount.quantize(PAISE, rounding=ROUND_HALF_UP)

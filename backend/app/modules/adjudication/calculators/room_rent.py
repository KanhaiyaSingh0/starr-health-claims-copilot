"""Room rent caps and proportionate charge calculations."""

from dataclasses import dataclass
from decimal import Decimal

from backend.app.modules.adjudication.calculators.money import money


@dataclass(frozen=True)
class RoomRentResult:
    billed: Decimal
    allowed: Decimal
    deduction: Decimal
    proportion: Decimal


def calculate_room_rent(
    billed: Decimal,
    daily_limit: Decimal,
    room_days: int,
) -> RoomRentResult:
    if billed < 0 or daily_limit < 0 or room_days < 1:
        raise ValueError("Room rent, limit, and room days must be non-negative and valid")
    allowed = money(min(billed, daily_limit * room_days))
    deduction = money(billed - allowed)
    proportion = Decimal("1") if billed == 0 else allowed / billed
    return RoomRentResult(
        billed=money(billed),
        allowed=allowed,
        deduction=deduction,
        proportion=proportion,
    )


def proportionate_deduction(amount: Decimal, allowed_room: Decimal, billed_room: Decimal) -> Decimal:
    if amount < 0 or allowed_room < 0 or billed_room < 0:
        raise ValueError("Proportionate calculation inputs cannot be negative")
    if billed_room == 0:
        return Decimal("0.00")
    ratio = min(Decimal("1"), allowed_room / billed_room)
    return money(amount * (Decimal("1") - ratio))

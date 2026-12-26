"""Policy §5.1 non-payable item calculation."""

import re
from decimal import Decimal

from backend.app.modules.adjudication.calculators.money import money
from backend.app.modules.adjudication.models import BillLineItem
from backend.app.modules.adjudication.policy_rules import (
    NON_PAYABLE_CATEGORIES,
    NON_PAYABLE_LABELS,
)


def is_non_payable(item: BillLineItem) -> bool:
    if item.category.value in NON_PAYABLE_CATEGORIES:
        return True
    normalized = re.sub(r"[^a-z0-9 ]+", " ", item.description.lower())
    normalized = " ".join(normalized.split())
    return normalized in NON_PAYABLE_LABELS


def non_payable_amount(item: BillLineItem) -> Decimal:
    return money(item.amount) if is_non_payable(item) else Decimal("0.00")

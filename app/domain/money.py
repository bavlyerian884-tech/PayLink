"""Exact money. Decimal everywhere, never float."""

from decimal import ROUND_HALF_UP, Decimal


def money(value: Decimal | int | str) -> Decimal:
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError("Amount must be finite")
    if amount < 0:
        raise ValueError("Amount cannot be negative")
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

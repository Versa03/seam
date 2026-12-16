from decimal import ROUND_DOWN, Decimal


def tip(amount: Decimal) -> Decimal:
    return (amount * Decimal("0.2")).quantize(Decimal("0.01"), rounding=ROUND_DOWN)

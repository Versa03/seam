def apply_tax(amount, rate=0.2, *, minimum=None, round_dp=None):
    """Compute tax on a non-negative amount at a rate in [0, 1]; optional minimum floor and rounding places."""
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount < 0:
        raise ValueError("amount must be a non-negative number")
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or rate < 0 or rate > 1:
        raise ValueError("rate must be between 0 and 1")
    tax = amount * rate
    if minimum is not None:
        if minimum < 0:
            raise ValueError("minimum must not be negative")
        if tax < minimum:
            tax = minimum
    if round_dp is not None:
        if round_dp < 0 or round_dp > 6:
            raise ValueError("round_dp must be 0-6")
        tax = round(tax, round_dp)
    if tax == 0:
        return 0.0
    return tax

def safe_divide(numerator, denominator, default=None):
    """Divide two numbers, returning default instead of raising when the denominator is zero."""
    if isinstance(numerator, bool) or not isinstance(numerator, (int, float)):
        raise ValueError("numerator must be a number")
    if isinstance(denominator, bool) or not isinstance(denominator, (int, float)):
        raise ValueError("denominator must be a number")
    if denominator == 0:
        return default
    return numerator / denominator

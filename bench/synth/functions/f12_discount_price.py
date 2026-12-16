def discount_price(cents, percent):
    """Apply an integer discount percent (0-100) to a non-negative price in cents; raise ValueError if out of range."""
    if isinstance(cents, bool) or isinstance(percent, bool):
        raise ValueError("cents and percent must be integers")
    if not isinstance(cents, int) or not isinstance(percent, int):
        raise ValueError("cents and percent must be integers")
    if cents < 0:
        raise ValueError("price must not be negative")
    if percent < 0 or percent > 100:
        raise ValueError("percent must be between 0 and 100")
    if percent == 100:
        return 0
    off = (cents * percent + 50) // 100
    result = cents - off
    if result < 0:
        return 0
    return result

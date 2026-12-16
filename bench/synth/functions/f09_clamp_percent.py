def clamp_percent(value, low=0, high=100):
    """Clamp a numeric percentage into [low, high]; raise ValueError when the bounds are reversed."""
    if low > high:
        raise ValueError("low must not exceed high")
    if value < low:
        return low
    if value > high:
        return high
    return value

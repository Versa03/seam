def round_to_step(value, step):
    """Round a number to the nearest multiple of a positive step, half away from zero."""
    if step <= 0:
        raise ValueError("step must be positive")
    quotient = value / step
    if quotient >= 0:
        rounded = int(quotient + 0.5)
    else:
        rounded = int(quotient - 0.5)
    result = rounded * step
    if isinstance(step, int) and isinstance(value, int):
        return int(result)
    return result

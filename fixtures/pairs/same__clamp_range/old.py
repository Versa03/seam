def clamp_range(x: int, hi: int = 10) -> int:
    if x < 0:
        return 0
    return min(x, hi)

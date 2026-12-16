def clamp_range(x: int, hi: int = 10) -> int:
    if x < 0:
        return 0
    if x > hi:
        return hi
    return x

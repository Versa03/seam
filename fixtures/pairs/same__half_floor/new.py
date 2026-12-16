def half_floor(x: int) -> int:
    q = x // 2
    r = x % 2
    return q + (r - r)

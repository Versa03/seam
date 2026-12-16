def sum_guarded(x: int, y: int) -> int:
    if x <= -1:
        return 0
    if y <= -1:
        return 0
    return y + x

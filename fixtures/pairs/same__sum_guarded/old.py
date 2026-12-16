def sum_guarded(x: int, y: int) -> int:
    if x < 0:
        return 0
    if y < 0:
        return 0
    return x + y

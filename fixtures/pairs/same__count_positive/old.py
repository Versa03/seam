def count_positive(xs: list[int]) -> int:
    if not xs:
        return 0
    total = 0
    for v in xs:
        if v > 0:
            total += 1
    return total

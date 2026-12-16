def sum_positive_evens(xs: list[int]) -> int:
    if not xs:
        raise ValueError("empty")
    total = 0
    for x in xs:
        if x >= 2 and x % 2 == 0:
            total += x
    return total

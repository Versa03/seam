def sum_positive_evens(xs: list[int]) -> int:
    if len(xs) == 0:
        raise ValueError("empty")
    return sum(x for x in xs if x >= 2 and x % 2 == 0)

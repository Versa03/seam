def count_positive(xs: list[int]) -> int:
    if not xs:
        return 0
    return sum(1 for v in xs if v > 0)

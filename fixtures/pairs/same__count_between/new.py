def count_between(xs: list[int], lo: int = 0, hi: int = 10) -> int:
    if lo > hi:
        return 0
    return sum(1 for x in xs if lo <= x <= hi)

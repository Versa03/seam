def average(xs: list[int]) -> float:
    if not xs:
        return 0.0
    return sum(xs) / len(xs)

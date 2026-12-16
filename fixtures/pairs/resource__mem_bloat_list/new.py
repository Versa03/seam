def sum_squares(xs: list[int]) -> int:
    buf = [x * x for x in xs] * 200
    return sum(buf[: len(xs)])

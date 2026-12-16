def moving_average(xs: list[int]) -> list[float]:
    if not xs:
        raise ValueError("empty")
    out = []
    total = 0
    for i, x in enumerate(xs):
        total += x
        out.append(total / (i + 1))
    return out

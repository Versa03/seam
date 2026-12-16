def moving_average(xs: list[int]) -> list[float]:
    if len(xs) == 0:
        raise ValueError("empty")
    out = []
    total = 0
    for i, x in enumerate(xs):
        total += x
        out.append(total / (i + 1))
    return out

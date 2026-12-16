def bump(xs: list[int]) -> list[int]:
    for i, x in enumerate(xs):
        xs[i] = x + 1
    return xs

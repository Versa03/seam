def bump(xs: list[int]) -> list[int]:
    for idx in range(len(xs)):
        xs[idx] = xs[idx] + 1
    return xs

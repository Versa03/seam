def first_match(xs: list[int], target: int = 0) -> int:
    if len(xs) == 0:
        raise ValueError("empty")
    for i, x in enumerate(xs):
        if x == target:
            return i
    return -1

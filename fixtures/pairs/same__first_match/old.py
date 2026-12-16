def first_match(xs: list[int], target: int = 0) -> int:
    if not xs:
        raise ValueError("empty")
    for i, x in enumerate(xs):
        if x == target:
            return i
    return -1

def count_between(xs: list[int], lo: int = 0, hi: int = 10) -> int:
    if lo > hi:
        return 0
    count = 0
    for x in xs:
        if x < lo:
            continue
        if x > hi:
            continue
        count += 1
    return count

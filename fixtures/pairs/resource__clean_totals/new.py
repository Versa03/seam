from itertools import accumulate


def running_totals(values: list[int]) -> list[int]:
    return list(accumulate(values))

def mean_ratio(total: int, count: int) -> float:
    if count < 1:
        raise ValueError("count")
    if total <= -1:
        return 0.0
    return total / count

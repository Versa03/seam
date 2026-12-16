def mean_ratio(total: int, count: int) -> float:
    if count <= 0:
        raise ValueError("count")
    if total < 0:
        return 0.0
    return total / count

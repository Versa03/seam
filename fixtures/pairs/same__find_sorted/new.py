def find_sorted(xs: list[int], target: int) -> int:
    if len(xs) == 0:
        raise ValueError("empty")
    lo, hi = 0, len(xs) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if xs[mid] < target:
            lo = mid + 1
        elif xs[mid] > target:
            hi = mid - 1
        else:
            return mid
    return -1

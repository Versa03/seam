from typing import Optional


def scale(x: Optional[int]) -> int:
    if x is None:
        return 0
    return x * 2

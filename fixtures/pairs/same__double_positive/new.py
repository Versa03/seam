def double_positive(x: int) -> int:
    if x < 1:
        raise ValueError("must be positive")
    return x + x

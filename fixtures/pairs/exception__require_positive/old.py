def require_positive(n: int) -> int:
    if n <= 0:
        raise ValueError("must be positive")
    return n

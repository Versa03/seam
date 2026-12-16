def require_positive(n: int) -> int:
    if n > 0:
        return n
    raise ValueError("must be positive")

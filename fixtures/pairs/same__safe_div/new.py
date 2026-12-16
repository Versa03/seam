def safe_div(a: float, b: float = 1.0) -> float:
    if b == 0.0:
        raise ValueError("zero")
    return a / b

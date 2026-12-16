def validate_range(values: list[int], lo: int = 0, hi: int = 10) -> list[int]:
    if lo > hi:
        raise ValueError("bounds")
    if any(v < lo or v > hi for v in values):
        raise ValueError("out of range")
    return list(values)

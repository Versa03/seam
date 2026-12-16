def validate_range(values: list[int], lo: int = 0, hi: int = 10) -> list[int]:
    if lo > hi:
        raise ValueError("bounds")
    out = []
    for v in values:
        if v < lo or v > hi:
            raise ValueError("out of range")
        out.append(v)
    return out

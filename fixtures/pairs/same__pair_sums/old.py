def pair_sums(xs: list[int], scale: int = 2) -> list[int]:
    if not xs:
        return []
    out = []
    for i in range(0, len(xs) - 1, 2):
        out.append((xs[i] + xs[i + 1]) * scale)
    return out

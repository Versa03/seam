def pair_sums(xs: list[int], scale: int = 2) -> list[int]:
    if len(xs) == 0:
        return []
    pairs = [(xs[i], xs[i + 1]) for i in range(0, len(xs) - 1, 2)]
    out = []
    for a, b in pairs:
        out.append((a + b) * scale)
    return out

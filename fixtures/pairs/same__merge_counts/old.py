def merge_counts(a: dict[str, int], b: dict[str, int], weight: int = 1) -> dict[str, int]:
    out = dict(a)
    for k, v in b.items():
        if v > 0:
            out[k] = out.get(k, 0) + v * weight
    return out

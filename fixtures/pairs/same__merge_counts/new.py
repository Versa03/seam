def merge_counts(a: dict[str, int], b: dict[str, int], weight: int = 1) -> dict[str, int]:
    extra = {k: v * weight for k, v in b.items() if v > 0}
    out = dict(a)
    for k, v in extra.items():
        out[k] = out.get(k, 0) + v
    return out

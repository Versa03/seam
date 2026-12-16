def with_key(d: dict[str, int], k: str, v: int) -> dict[str, int]:
    out = dict(d)
    out[k] = v
    return out

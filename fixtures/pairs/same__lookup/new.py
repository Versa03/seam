def lookup(scores: dict[str, int], key: str, default: int = 0) -> int:
    value = scores.get(key)
    if value is None:
        return default
    return value

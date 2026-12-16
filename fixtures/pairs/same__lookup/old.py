def lookup(scores: dict[str, int], key: str, default: int = 0) -> int:
    if key in scores:
        return scores[key]
    return default

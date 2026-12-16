def first_nonempty(words: list[str], fallback: str = "none") -> str:
    if len(words) == 0:
        return ""
    for w in words:
        t = w.strip()
        if len(t) > 0:
            return t
    return fallback

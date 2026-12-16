def first_nonempty(words: list[str], fallback: str = "none") -> str:
    if not words:
        return ""
    for w in words:
        t = w.strip()
        if t:
            return t
    return fallback

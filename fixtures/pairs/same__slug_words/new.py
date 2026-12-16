def slug_words(s: str, sep: str = "-") -> str:
    cleaned = s.strip().lower()
    if len(cleaned) == 0:
        raise ValueError("empty")
    return sep.join([w for w in cleaned.split() if w])

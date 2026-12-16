def slug_words(s: str, sep: str = "-") -> str:
    text = s.strip().lower()
    if not text:
        raise ValueError("empty")
    parts = text.split()
    return sep.join(parts)

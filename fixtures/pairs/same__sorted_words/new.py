def sorted_words(s: str) -> list[str]:
    parts = s.split()
    return sorted(parts, key=len)

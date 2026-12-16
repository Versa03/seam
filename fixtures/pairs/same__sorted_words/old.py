def sorted_words(s: str) -> list[str]:
    return sorted(s.split(), key=len)

def dedupe_sorted(words: list[str]) -> list[str]:
    cleaned = [w.strip().lower() for w in words]
    unique = sorted(set(w for w in cleaned if w))
    return unique

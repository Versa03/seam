def char_counts(s: str, limit: int = 2) -> list[tuple[str, int]]:
    text = s.strip().lower()
    counts = {ch: text.count(ch) for ch in set(text) if ch != " "}
    items = [(ch, n) for ch, n in counts.items() if n >= limit]
    return sorted(items, key=lambda pair: (-pair[1], pair[0]))

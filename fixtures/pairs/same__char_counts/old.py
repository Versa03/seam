def char_counts(s: str, limit: int = 2) -> list[tuple[str, int]]:
    text = s.strip().lower()
    counts = {}
    for ch in text:
        if ch == " ":
            continue
        counts[ch] = counts.get(ch, 0) + 1
    items = [(ch, n) for ch, n in counts.items() if n >= limit]
    return sorted(items, key=lambda p: (-p[1], p[0]))

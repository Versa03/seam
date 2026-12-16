def dedupe_sorted(words: list[str]) -> list[str]:
    seen = set()
    out = []
    for w in words:
        key = w.strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    out.sort()
    return out

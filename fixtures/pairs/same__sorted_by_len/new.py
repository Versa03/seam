def sorted_by_len(items: list[str]) -> list[str]:
    return sorted(items, key=lambda w: len(w))

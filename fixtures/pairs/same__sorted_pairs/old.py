def sorted_pairs(items: list[tuple[str, int]], reverse: bool = False) -> list[tuple[str, int]]:
    if len(items) < 2:
        return list(items)
    return sorted(items, key=lambda p: (p[1], p[0]), reverse=reverse)

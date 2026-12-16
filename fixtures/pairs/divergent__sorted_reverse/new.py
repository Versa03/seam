def by_score(items: list[tuple[int, int]]) -> list[tuple[int, int]]:
    return sorted(items, key=lambda pair: pair[0], reverse=True)

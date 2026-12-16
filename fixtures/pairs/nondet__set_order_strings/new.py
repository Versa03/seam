def first_items(s: str) -> list[str]:
    items = {s + c for c in "abcdefgh"}
    return list(items)

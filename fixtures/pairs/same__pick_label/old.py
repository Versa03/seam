def pick_label(code: int, labels: dict[int, str] | None = None) -> str:
    table = {1: "one", 2: "two"} if labels is None else labels
    if code in table:
        return table[code]
    if code < 1:
        return "low"
    return "other"

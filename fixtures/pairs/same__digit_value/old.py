def digit_value(ch: str) -> int:
    ch = ch.strip().lower()
    if len(ch) != 1:
        raise ValueError("single char")
    table = {"i": 1, "v": 5, "x": 10}
    if ch not in table:
        raise KeyError(ch)
    return table[ch]

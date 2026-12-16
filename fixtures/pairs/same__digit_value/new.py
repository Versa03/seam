def digit_value(ch: str) -> int:
    ch = ch.strip().lower()
    if len(ch) != 1:
        raise ValueError("single char")
    values = {"i": 1, "v": 5, "x": 10}
    if ch in values:
        return values[ch]
    raise KeyError(ch)

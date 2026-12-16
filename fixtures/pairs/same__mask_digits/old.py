def mask_digits(s: str | None, mask: str = "*") -> str:
    if s is None:
        raise ValueError("null")
    out = ""
    for ch in s:
        if ch.isdigit():
            out += mask
        else:
            out += ch
    return out

def mask_digits(s: str | None, mask: str = "*") -> str:
    if s is None:
        raise ValueError("null")
    return "".join(mask if ch.isdigit() else ch for ch in s)

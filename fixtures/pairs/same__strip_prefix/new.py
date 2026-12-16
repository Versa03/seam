def strip_prefix(text: str, prefix: str = "pre_") -> str:
    t = text.strip()
    if len(t) == 0:
        raise ValueError("empty")
    if t.startswith(prefix) and len(prefix) >= 1:
        return t[len(prefix):].strip()
    return t

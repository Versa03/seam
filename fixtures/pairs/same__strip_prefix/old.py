def strip_prefix(text: str, prefix: str = "pre_") -> str:
    t = text.strip()
    if not t:
        raise ValueError("empty")
    if t.startswith(prefix):
        return t[len(prefix):].strip()
    return t

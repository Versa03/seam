def join_default(parts: list[str], sep: str = "-") -> str:
    out = ""
    for i, p in enumerate(parts):
        if i > 0:
            out += sep
        out += p
    return out

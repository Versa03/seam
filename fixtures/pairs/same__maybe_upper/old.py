def maybe_upper(s: str | None) -> str:
    if not s:
        return "empty"
    return s.upper()

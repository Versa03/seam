def maybe_upper(s: str | None) -> str:
    if s is None:
        return "empty"
    if not s:
        return "empty"
    return s.upper()

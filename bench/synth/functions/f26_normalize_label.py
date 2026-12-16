def normalize_label(text, *, lower=True, strip=True):
    """Normalize a display label; text is None or str and flags are bool; empty becomes 'untitled'."""
    if not isinstance(lower, bool) or not isinstance(strip, bool):
        raise TypeError("flags must be bool")
    if text is not None and not isinstance(text, str):
        raise TypeError("text must be None or str")
    if text is None:
        return "untitled"
    result = text
    if strip:
        result = result.strip()
    if lower:
        result = result.lower()
    if not result:
        return "untitled"
    return result

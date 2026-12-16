def truncate_text(text, max_chars=40, suffix="..."):
    """Shorten text to at most max_chars characters using suffix; None becomes '' and max_chars must be positive."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars <= 0:
        raise ValueError("max_chars must be a positive integer")
    if text is None:
        return ""
    if suffix is None:
        suffix = ""
    whole = str(text)
    if len(whole) <= max_chars:
        return whole
    keep = max_chars - len(suffix)
    if keep <= 0:
        return suffix[:max_chars]
    return whole[:keep] + suffix

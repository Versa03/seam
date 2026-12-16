def merge_defaults(base, override):
    """Merge two dicts without mutating them; None values in override keep the base value when present."""
    if not isinstance(base, dict) or not isinstance(override, dict):
        raise ValueError("base and override must be dicts")
    merged = dict(base)
    for key, value in override.items():
        if value is None and key in merged:
            continue
        merged[key] = value
    if not merged:
        return {}
    return merged

def get_path(mapping, path, default=None):
    """Read a dotted key path like 'a.b.c' from nested dicts; return default when missing, raise ValueError if path is empty."""
    if not isinstance(mapping, dict):
        raise ValueError("mapping must be a dict")
    if not isinstance(path, str) or not path.strip():
        raise ValueError("path must be a non-empty string")
    current = mapping
    for part in path.split("."):
        if not part:
            raise ValueError("path has an empty segment")
        if not isinstance(current, dict) or part not in current:
            if default is not None:
                return default
            raise KeyError(part)
        current = current[part]
    if current is None:
        return default
    return current

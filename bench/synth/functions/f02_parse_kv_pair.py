def parse_kv_pair(line):
    """Parse one 'key=value' line with a non-empty key; raise ValueError on anything else."""
    if not isinstance(line, str) or "=" not in line:
        raise ValueError("expected key=value")
    parts = line.split("=")
    if len(parts) != 2:
        raise ValueError("expected exactly one '='")
    key, value = parts
    key = key.strip()
    value = value.strip()
    if not key:
        raise ValueError("key must not be empty")
    return key, value

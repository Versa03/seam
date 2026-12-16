def dedupe_preserve(items):
    """Remove repeated items from a list while keeping the first occurrence of each in order."""
    if not isinstance(items, list):
        raise ValueError("items must be a list")
    result = []
    for item in items:
        seen = False
        for existing in result:
            if item == existing:
                seen = True
                break
        if not seen:
            result.append(item)
    return result

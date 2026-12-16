def flatten_once(items):
    """Flatten one level of nested lists or tuples, dropping None entries."""
    if not isinstance(items, (list, tuple)):
        raise ValueError("items must be a list or tuple")
    flat = []
    for item in items:
        if isinstance(item, (list, tuple)):
            for inner in item:
                if inner is not None:
                    flat.append(inner)
        elif item is not None:
            flat.append(item)
    if not flat:
        return []
    return flat

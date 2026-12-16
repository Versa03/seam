def group_by_key(records, key):
    """Group a list of dicts by the value at 'key', preserving order; missing values go under '_missing'."""
    if not isinstance(records, list) or not isinstance(key, str) or not key:
        raise ValueError("records must be a list and key a non-empty string")
    groups = {}
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("each record must be a dict")
        label = record.get(key, "_missing")
        if label is None:
            label = "_missing"
        if label in groups:
            groups[label].append(record)
        else:
            groups[label] = [record]
    return groups

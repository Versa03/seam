def sum_by_key(records, key):
    """Sum numeric values stored under 'key' in each dict record; skip records without a number."""
    if not isinstance(records, list) or not isinstance(key, str) or not key:
        raise ValueError("records must be a list and key a non-empty string")
    total = 0
    for record in records:
        if not isinstance(record, dict):
            continue
        value = record.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        total += value
    return total

def normalize_tags(raw: str, sep: str = ",") -> list[str]:
    if not raw:
        return []
    tags = []
    for part in raw.split(sep):
        t = part.strip().lower()
        if t:
            tags.append(t)
    tags.sort()
    return tags

def normalize_tags(raw: str, sep: str = ",") -> list[str]:
    if len(raw) == 0:
        return []
    tags = sorted(p.strip().lower() for p in raw.split(sep) if p.strip())
    return tags

def slugify(s: str) -> str:
    parts = s.split(" ")
    return "-".join(p.lower() for p in parts)

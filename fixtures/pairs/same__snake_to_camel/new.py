def snake_to_camel(name: str) -> str:
    cleaned = name.strip()
    if len(cleaned) == 0:
        return ""
    parts = [p for p in cleaned.split("_") if p]
    if len(parts) == 0:
        return ""
    out = parts[0].lower()
    for p in parts[1:]:
        out += p.capitalize()
    return out

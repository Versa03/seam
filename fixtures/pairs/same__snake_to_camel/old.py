def snake_to_camel(name: str) -> str:
    parts = [p for p in name.strip().split("_") if p]
    if not parts:
        return ""
    first = parts[0].lower()
    rest = [p.capitalize() for p in parts[1:]]
    return first + "".join(rest)

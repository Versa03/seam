def snake_to_title(name):
    """Convert a snake_case or kebab-case identifier like 'http_status' to 'Http Status'."""
    cleaned = name.replace("-", "_").strip("_")
    if not cleaned:
        return ""
    words = cleaned.split("_")
    result = []
    for word in words:
        if word:
            result.append(word[0].upper() + word[1:].lower())
    return " ".join(result)

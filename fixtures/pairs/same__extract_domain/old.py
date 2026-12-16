def extract_domain(email: str) -> str:
    text = email.strip().lower()
    if "@" not in text:
        raise ValueError("no at")
    local, _, domain = text.partition("@")
    if not local:
        raise ValueError("no local")
    return domain.strip()

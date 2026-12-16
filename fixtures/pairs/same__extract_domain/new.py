def extract_domain(email: str) -> str:
    text = email.strip().lower()
    if "@" not in text:
        raise ValueError("no at")
    local, domain = text.split("@", 1)
    if len(local) == 0:
        raise ValueError("no local")
    return domain.strip()

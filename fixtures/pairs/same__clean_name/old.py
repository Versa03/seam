def clean_name(s: str) -> str:
    t = s.strip()
    if not t:
        raise ValueError("blank")
    return t

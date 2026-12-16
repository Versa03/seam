def clean_name(s: str) -> str:
    if not s.strip():
        raise ValueError("blank")
    return s.strip()

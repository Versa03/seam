def check_password(pw: str, min_len: int = 8) -> str:
    t = pw.strip()
    if len(t) < min_len:
        raise ValueError("short")
    if t.lower() == t:
        return "lower"
    return "mixed"

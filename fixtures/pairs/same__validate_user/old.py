def validate_user(name: str, age: int = 18) -> str:
    clean = name.strip()
    if not clean:
        raise ValueError("empty name")
    if age < 0:
        raise ValueError("age")
    return f"{clean}:{age}"

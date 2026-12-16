def validate_user(name: str, age: int = 18) -> str:
    clean = name.strip()
    if len(clean) == 0:
        raise ValueError("empty name")
    if age < 0:
        raise ValueError("age")
    return clean + ":" + str(age)

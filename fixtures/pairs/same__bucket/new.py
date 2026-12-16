def bucket(age: int, child: int = 12) -> str:
    if age < 0:
        return "invalid"
    if age < child:
        return "child"
    if age >= 65:
        return "senior"
    return "adult"

def grade_band(score: int) -> str:
    if score < 80:
        return "C"
    if score < 90:
        return "B"
    return "A"

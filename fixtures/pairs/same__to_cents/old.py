def to_cents(dollars: float) -> int:
    if dollars < 0:
        raise ValueError("negative")
    return round(dollars * 100)

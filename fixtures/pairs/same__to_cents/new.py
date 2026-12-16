def to_cents(dollars: float) -> int:
    if dollars < 0.0:
        raise ValueError("negative")
    cents = dollars * 100
    return int(round(cents))

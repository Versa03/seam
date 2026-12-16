def format_price(cents: int, currency: str = "$") -> str:
    if cents < 0:
        raise ValueError("negative")
    whole = (cents - cents % 100) // 100
    frac = cents - whole * 100
    return f"{currency}{whole}.{frac:02d}"

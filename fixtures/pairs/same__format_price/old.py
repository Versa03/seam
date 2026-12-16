def format_price(cents: int, currency: str = "$") -> str:
    if cents < 0:
        raise ValueError("negative")
    return f"{currency}{cents // 100}.{cents % 100:02d}"

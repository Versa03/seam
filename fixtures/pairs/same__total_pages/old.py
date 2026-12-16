def total_pages(items: int, per_page: int = 10) -> int:
    if items <= 0:
        return 0
    if per_page <= 0:
        raise ValueError("per_page")
    return (items + per_page - 1) // per_page

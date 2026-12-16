def total_pages(items: int, per_page: int = 10) -> int:
    if items < 1:
        return 0
    if per_page < 1:
        raise ValueError("per_page")
    pages = items // per_page
    if items % per_page:
        pages += 1
    return pages

def parse_iso_date(text):
    """Parse an ISO date string 'YYYY-MM-DD' and return (year, month, day), raising ValueError if invalid."""
    if not isinstance(text, str):
        raise ValueError("date must be a string")
    parts = text.split("-")
    if len(parts) != 3:
        raise ValueError("expected YYYY-MM-DD")
    if len(parts[0]) != 4 or len(parts[1]) != 2 or len(parts[2]) != 2:
        raise ValueError("date parts have wrong width")
    if not all(p.isdigit() for p in parts):
        raise ValueError("date parts must be digits")
    year, month, day = int(parts[0]), int(parts[1]), int(parts[2])
    if year < 1 or year > 9999:
        raise ValueError("year out of range")
    if not (1 <= month <= 12):
        raise ValueError("month out of range")
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    lengths = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    if day < 1 or day > lengths[month - 1]:
        raise ValueError("day out of range")
    return year, month, day

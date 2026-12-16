def add_days(iso_date, days):
    """Add an integer day offset to an ISO date 'YYYY-MM-DD' and return the new ISO date string."""
    if not isinstance(iso_date, str):
        raise ValueError("date must be a string")
    if isinstance(days, bool) or not isinstance(days, int):
        raise ValueError("days must be an integer")
    if days < -36500 or days > 36500:
        raise ValueError("offset out of range")
    parts = iso_date.split("-")
    if len(parts) != 3 or [len(p) for p in parts] != [4, 2, 2]:
        raise ValueError("expected YYYY-MM-DD")
    if not all(p.isdigit() for p in parts):
        raise ValueError("date parts must be digits")
    year, month, day = int(parts[0]), int(parts[1]), int(parts[2])
    if year < 1 or year > 9999 or month < 1 or month > 12 or day < 1 or day > 31:
        raise ValueError("date out of range")
    is_leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    month_days = [31, 29 if is_leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    if day > month_days[month - 1]:
        raise ValueError("invalid calendar day")
    y = year - (1 if month <= 2 else 0)
    era = y // 400
    yoe = y - era * 400
    doy = (153 * (month + (-3 if month > 2 else 9)) + 2) // 5 + day - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    z = era * 146097 + doe + days
    era2 = z // 146097
    doe2 = z - era2 * 146097
    yoe2 = (doe2 - doe2 // 1460 + doe2 // 36524 - doe2 // 146096) // 365
    y2 = yoe2 + era2 * 400
    doy2 = doe2 - (365 * yoe2 + yoe2 // 4 - yoe2 // 100)
    mp = (5 * doy2 + 2) // 153
    d2 = doy2 - (153 * mp + 2) // 5 + 1
    m2 = mp + (3 if mp < 10 else -9)
    y2 = y2 + (1 if m2 <= 2 else 0)
    if y2 < 1 or y2 > 9999:
        raise ValueError("result out of range")
    return f"{y2:04d}-{m2:02d}-{d2:02d}"

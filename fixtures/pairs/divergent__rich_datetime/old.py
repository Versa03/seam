from datetime import datetime, timedelta


def add_ms(dt: datetime, delta: timedelta) -> datetime:
    return dt + delta

from datetime import datetime, timedelta


def add_ms(dt: datetime, delta: timedelta) -> datetime:
    return dt + timedelta(days=delta.days, seconds=delta.seconds)

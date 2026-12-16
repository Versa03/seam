import time


def time_now(x: int) -> int:
    now = int(time.time())
    return now + x

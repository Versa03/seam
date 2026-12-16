COUNTER = 0


def bump(x: int) -> int:
    global COUNTER
    COUNTER += 1
    total = COUNTER
    return total + x

def clamp_list(xs: list[int], hi: int = 100) -> list[int]:
    return [0 if x < 0 else hi if x > hi else x for x in xs]

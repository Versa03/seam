def clamp_list(xs: list[int], hi: int = 100) -> list[int]:
    out = []
    for x in xs:
        if x < 0:
            out.append(0)
        elif x > hi:
            out.append(hi)
        else:
            out.append(x)
    return out

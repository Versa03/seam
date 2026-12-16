def strip_edges(s: str, fill: str = "?") -> str:
    t = s.strip()
    if not t:
        return fill * 3
    if len(t) < 2:
        return t
    return t[0] + t[1:-1] + t[-1]

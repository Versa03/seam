def lookup(d: dict[str, int], k: str) -> int:
    try:
        return d[k]
    except KeyError as exc:
        raise ValueError(str(exc)) from None

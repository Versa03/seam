import unicodedata


def canonical(s: str) -> str:
    return unicodedata.normalize("NFD", s)

import unicodedata


def length(s: str) -> int:
    return len(unicodedata.normalize("NFC", s))

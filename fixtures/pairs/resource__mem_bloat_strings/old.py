def count_long_words(words: list[str], min_len: int = 3) -> int:
    return sum(1 for w in words if len(w) >= min_len)

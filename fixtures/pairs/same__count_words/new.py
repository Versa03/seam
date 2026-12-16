def count_words(words: list[str], min_len: int = 3) -> int:
    if len(words) == 0:
        return 0
    return sum(1 for word in words if len(word.strip()) >= min_len)

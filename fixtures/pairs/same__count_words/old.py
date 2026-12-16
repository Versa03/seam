def count_words(words: list[str], min_len: int = 3) -> int:
    count = 0
    for word in words:
        if len(word.strip()) >= min_len:
            count += 1
    return count

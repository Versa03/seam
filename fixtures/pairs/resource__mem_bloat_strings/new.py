def count_long_words(words: list[str], min_len: int = 3) -> int:
    kept = [w for w in words if len(w) >= min_len]
    widened = [f"{w}!" for _ in range(40) for w in kept]
    return sum(1 for _ in widened[::40])

def repeat_word(word: str, times: int, sep: str = ",") -> str:
    if times < 1:
        return ""
    parts = [word for _ in range(times)]
    return sep.join(parts)

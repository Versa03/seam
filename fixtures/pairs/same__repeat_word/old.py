def repeat_word(word: str, times: int, sep: str = ",") -> str:
    if times <= 0:
        return ""
    return sep.join([word] * times)

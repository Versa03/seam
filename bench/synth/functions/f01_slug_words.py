def slug_words(text):
    """Turn free text into a lowercase hyphen-separated slug, e.g. 'Hello, World!' -> 'hello-world'."""
    words = []
    current = []
    for ch in text:
        if ch.isalnum():
            current.append(ch.lower())
        elif current:
            words.append("".join(current))
            current = []
    if current:
        words.append("".join(current))
    if not words:
        return ""
    return "-".join(words)

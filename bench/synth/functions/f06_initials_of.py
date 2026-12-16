def initials_of(full_name):
    """Return uppercase initials for a name like 'Ada Lovelace' -> 'AL'; raise ValueError if no letters."""
    if not isinstance(full_name, str):
        raise ValueError("name must be text")
    letters = []
    for word in full_name.split():
        for ch in word:
            if ch.isalpha():
                letters.append(ch.upper())
                break
    if not letters:
        raise ValueError("name has no letters")
    if len(letters) > 4:
        return "".join(letters[:4]) + "."
    return "".join(letters)

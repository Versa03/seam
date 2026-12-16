def validate_username(name):
    """Check a username: 3-16 chars, starts with a lowercase letter, then lowercase letters, digits or '_'."""
    if not isinstance(name, str):
        raise ValueError("username must be text")
    if not (3 <= len(name) <= 16):
        raise ValueError("username length must be 3-16")
    if not ("a" <= name[0] <= "z"):
        raise ValueError("username must start with a lowercase letter")
    for ch in name[1:]:
        if not (("a" <= ch <= "z") or ("0" <= ch <= "9") or ch == "_"):
            raise ValueError("invalid character in username")
    return True

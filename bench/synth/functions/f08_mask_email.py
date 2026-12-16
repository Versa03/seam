def mask_email(address):
    """Mask the local part of an email like 'ada@example.com' -> 'a*a@example.com'; raise ValueError if malformed."""
    if not isinstance(address, str) or address.count("@") != 1:
        raise ValueError("email must contain one '@'")
    local, domain = address.split("@")
    if not local or not domain or "." not in domain:
        raise ValueError("email needs local part and dotted domain")
    if domain.startswith(".") or domain.endswith(".") or " " in address:
        raise ValueError("email domain is malformed")
    if len(local) == 1:
        masked = "*"
    elif len(local) == 2:
        masked = local[0] + "*"
    else:
        masked = local[0] + "*" * (len(local) - 2) + local[-1]
    return masked + "@" + domain

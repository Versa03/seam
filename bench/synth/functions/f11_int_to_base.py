def int_to_base(number, base):
    """Render a non-negative integer in base 2-36 (digits 0-9, a-z); raise ValueError for bad input."""
    if not isinstance(number, int) or not isinstance(base, int):
        raise ValueError("number and base must be integers")
    if isinstance(number, bool) or base < 2 or base > 36:
        raise ValueError("base must be between 2 and 36")
    if number < 0:
        raise ValueError("number must not be negative")
    if number == 0:
        return "0"
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = []
    n = number
    while n > 0:
        n, rem = divmod(n, base)
        out.append(digits[rem])
    return "".join(reversed(out))

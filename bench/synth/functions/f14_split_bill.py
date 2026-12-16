def split_bill(total_cents, people):
    """Split a non-negative bill in cents among a positive number of people, returning (share, remainder)."""
    if isinstance(total_cents, bool) or isinstance(people, bool):
        raise ValueError("total and people must be integers")
    if not isinstance(total_cents, int) or not isinstance(people, int):
        raise ValueError("total and people must be integers")
    if total_cents < 0:
        raise ValueError("total must not be negative")
    if people <= 0:
        raise ValueError("people must be positive")
    share, remainder = divmod(total_cents, people)
    if remainder == 0:
        return share, 0
    return share, remainder

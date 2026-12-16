def quadratic_roots(a, b, c):
    """Return the sorted real roots of a*x^2 + b*x + c; raise ValueError if a is 0 or roots are not real."""
    if a == 0:
        raise ValueError("a must be nonzero")
    disc = b * b - 4 * a * c
    if disc < 0:
        raise ValueError("no real roots")
    if disc == 0:
        root = -b / (2 * a)
        return (root, root)
    root_disc = disc ** 0.5
    r1 = (-b - root_disc) / (2 * a)
    r2 = (-b + root_disc) / (2 * a)
    if r1 <= r2:
        return (r1, r2)
    return (r2, r1)

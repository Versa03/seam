from collections.abc import Iterator


def values(n: int) -> Iterator[int]:
    for i in range(n):
        yield i
    raise ValueError("exhausted")

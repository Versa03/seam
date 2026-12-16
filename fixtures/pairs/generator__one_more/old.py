from collections.abc import Iterator


def countdown(n: int) -> Iterator[int]:
    for i in range(n, 0, -1):
        yield i

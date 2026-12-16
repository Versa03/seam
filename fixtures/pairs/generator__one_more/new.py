from collections.abc import Iterator


def countdown(n: int) -> Iterator[int]:
    for i in range(n, -1, -1):
        yield i

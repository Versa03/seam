from collections.abc import Iterator


def items(n: int) -> Iterator[int]:
    return (i for i in range(n))

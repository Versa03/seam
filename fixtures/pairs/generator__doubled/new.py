from collections.abc import Iterator


def doubled(xs: list[int]) -> Iterator[int]:
    for value in xs:
        yield value * 2

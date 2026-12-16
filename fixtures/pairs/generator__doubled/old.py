from collections.abc import Iterator


def doubled(xs: list[int]) -> Iterator[int]:
    for x in xs:
        yield x * 2

def object_ids(x: int) -> list[int]:
    class Tok:
        pass
    objs = {Tok() for _ in range(5)}
    return [id(o) for o in objs]

def object_ids(x: int) -> list[int]:
    class Tok:
        pass
    a = Tok()
    b = Tok()
    c = Tok()
    objs = {a, b, c, Tok(), Tok()}
    return [id(o) for o in objs]

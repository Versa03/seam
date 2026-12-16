def id_object(x: int) -> int:
    obj = object()
    return x + id(obj)

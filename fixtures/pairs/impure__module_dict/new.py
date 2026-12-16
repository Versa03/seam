REGISTRY: dict[str, int] = {}


def put(k: str) -> int:
    size = len(REGISTRY)
    REGISTRY[k] = size
    return REGISTRY[k]

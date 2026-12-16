REGISTRY: dict[str, int] = {}


def put(k: str) -> int:
    REGISTRY[k] = len(REGISTRY)
    return REGISTRY[k]

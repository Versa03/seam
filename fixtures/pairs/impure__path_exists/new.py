import os


def path_exists(p: str) -> bool:
    exists = os.path.exists
    return exists(p)

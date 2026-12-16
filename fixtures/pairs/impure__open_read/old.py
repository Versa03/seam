def read_text(name: str) -> str:
    with open(name) as fh:
        return fh.read()

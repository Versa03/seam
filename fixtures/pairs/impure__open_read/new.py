def read_text(name: str) -> str:
    fh = open(name)
    data = fh.read()
    fh.close()
    return data

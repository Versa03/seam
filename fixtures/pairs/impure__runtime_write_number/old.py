def write_number(n: int) -> int:
    path = f"__seam_missing_dir__/out_{n}.txt"
    with open(path, "w") as fh:
        fh.write(str(n))
    return n

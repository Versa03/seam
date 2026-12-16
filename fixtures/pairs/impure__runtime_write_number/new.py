def write_number(n: int) -> int:
    path = f"__seam_missing_dir__/out_{n}.txt"
    fh = open(path, "w")
    fh.write(str(n))
    fh.close()
    return n + 0

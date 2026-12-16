def write_named(name: str) -> int:
    path = "".join(["__seam_missing_dir__/tmp_", name, ".txt"])
    with open(path, "w") as fh:
        fh.write(name)
    return len(name)

def write_named(name: str) -> int:
    path = "__seam_missing_dir__/tmp_" + name + ".txt"
    fh = open(path, "w")
    fh.write(name)
    fh.close()
    return len(name)

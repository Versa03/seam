def compare_versions(left, right):
    """Compare two 'X.Y.Z' version strings, returning -1, 0 or 1; raise ValueError if malformed."""
    def parse(version):
        if not isinstance(version, str):
            raise ValueError("version must be a string")
        parts = version.split(".")
        if len(parts) != 3:
            raise ValueError("version must have three parts")
        nums = []
        for part in parts:
            if not part.isdigit():
                raise ValueError("version parts must be digits")
            nums.append(int(part))
        return tuple(nums)
    a = parse(left)
    b = parse(right)
    if a < b:
        return -1
    if a > b:
        return 1
    return 0

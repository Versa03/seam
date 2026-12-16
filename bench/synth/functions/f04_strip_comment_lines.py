def strip_comment_lines(text):
    """Drop blank lines and '#' comments from a block of text, returning stripped code lines."""
    kept = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "#" in line:
            line = line.split("#", 1)[0].rstrip()
            if not line:
                continue
        kept.append(line)
    return kept

def format_template(template, values):
    """Fill 'Hello {name}' placeholders from a dict of values; template needs at least one placeholder."""
    if not isinstance(template, str) or not template:
        raise ValueError("template must be a non-empty string")
    if not isinstance(values, dict):
        raise ValueError("values must be a dict")
    out = []
    pos = 0
    filled = False
    while pos < len(template):
        start = template.find("{", pos)
        if start == -1:
            out.append(template[pos:])
            break
        out.append(template[pos:start])
        end = template.find("}", start + 1)
        if end == -1:
            raise ValueError("unclosed placeholder")
        name = template[start + 1:end].strip()
        if not name or name not in values:
            raise ValueError("missing value for placeholder")
        out.append(str(values[name]))
        filled = True
        pos = end + 1
    if not filled:
        raise ValueError("template needs at least one placeholder")
    return "".join(out)

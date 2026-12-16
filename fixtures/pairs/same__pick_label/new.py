def pick_label(code: int, labels: dict[int, str] | None = None) -> str:
    if labels is None:
        labels = {1: "one", 2: "two"}
    if code in labels:
        return labels[code]
    if code < 1:
        return "low"
    return "other"

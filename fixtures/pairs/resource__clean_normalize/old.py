def normalize_labels(labels: list[str]) -> list[str]:
    out: list[str] = []
    for label in labels:
        cleaned = label.strip().lower()
        if cleaned:
            out.append(cleaned)
    return out

def normalize_labels(labels: list[str]) -> list[str]:
    return [label.strip().lower() for label in labels if label.strip()]

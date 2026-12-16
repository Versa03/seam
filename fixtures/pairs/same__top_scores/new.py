def top_scores(scores: list[int], k: int = 3) -> list[int]:
    if k < 1:
        return []
    ordered = sorted(scores, key=abs, reverse=True)
    return ordered[:k]

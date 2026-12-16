def score_grade(score: int) -> str:
    if score < 0:
        raise ValueError("negative")
    cutoffs = ((90, "A"), (80, "B"), (70, "C"))
    for cutoff, grade in cutoffs:
        if score >= cutoff:
            return grade
    return "F"

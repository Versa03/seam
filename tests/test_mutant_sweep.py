"""Classification of oracle answers in the mutant sweep."""
from tools.mutant_sweep import classify


def test_classify_distinguishable():
    assert classify({"outcome": "difference", "pass": "fixture"}) == "distinguishable"


def test_classify_strategy_limited():
    assert classify({"outcome": "difference", "pass": "unrestricted"}) == "strategy_limited"


def test_classify_dropped():
    assert classify({"outcome": "no_difference"}) == "dropped"
    assert classify({"outcome": "no_difference", "pass": "fixture"}) == "dropped"


def test_classify_unclassified_outcomes():
    assert classify({"outcome": "error", "detail": "boom"}) == "unclassified"
    assert classify({}) == "unclassified"


def test_classify_missing_or_invalid_pass_is_unclassified():
    assert classify({"outcome": "difference"}) == "unclassified"
    assert classify({"outcome": "difference", "pass": None}) == "unclassified"
    assert classify({"outcome": "difference", "pass": "other"}) == "unclassified"
    assert classify({"outcome": "difference", "pass": 1}) == "unclassified"

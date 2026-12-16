"""Unit tests for demo/sample_pkg/textkit.py."""
from __future__ import annotations

import pytest

from demo.sample_pkg import textkit


@pytest.mark.parametrize(
    ("raw", "upper", "expected"),
    [
        ("device_type", True, "DeviceType"),
        ("device_type", False, "deviceType"),
        ("product", True, "Product"),
        ("special_guest", True, "SpecialGuest"),
        ("area51_controller", False, "area51Controller"),
        ("", True, ""),
    ],
)
def test_camelize(raw: str, upper: bool, expected: str):
    assert textkit.camelize(raw, upper) == expected


@pytest.mark.parametrize(
    ("number", "suffix", "full"),
    [
        (0, "th", "0th"),
        (1, "st", "1st"),
        (2, "nd", "2nd"),
        (3, "rd", "3rd"),
        (4, "th", "4th"),
        (11, "th", "11th"),
        (12, "th", "12th"),
        (13, "th", "13th"),
        (21, "st", "21st"),
        (-1021, "st", "-1021st"),
    ],
)
def test_ordinal_and_ordinalize(number: int, suffix: str, full: str):
    assert textkit.ordinal(number) == suffix
    assert textkit.ordinalize(number) == full


def test_register_rule(monkeypatch):
    rules: dict[str, str] = {}
    monkeypatch.setattr(textkit, "IRREGULAR_RULES", rules)
    textkit.register_rule("Person", "People")
    assert rules == {"person": "people"}

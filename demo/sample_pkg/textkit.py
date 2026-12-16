"""Small synthetic text utilities for demonstrating Seam behavior receipts."""
from __future__ import annotations

import logging
import re

IRREGULAR_RULES: dict[str, str] = {}


def camelize(text: str, uppercase_first_letter: bool = True) -> str:
    """Convert snake_case words into CamelCase."""
    if uppercase_first_letter:
        return re.sub(r"(?:^|_)(.)", lambda match: match.group(1).upper(), text)
    return text[:1].lower() + camelize(text)[1:]


def ordinal(number: int) -> str:
    """Return the English ordinal suffix for an integer."""
    value = abs(int(number))
    if value % 100 in (11, 12, 13):
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")


def ordinalize(number: int) -> str:
    """Format an integer with its English ordinal suffix."""
    return "{}{}".format(number, ordinal(number))


def register_rule(singular: str, plural: str) -> None:
    """Record an irregular word mapping in module state."""
    logging.getLogger(__name__).debug(
        "registering rule %s -> %s", singular, plural
    )
    IRREGULAR_RULES[singular.lower()] = plural.lower()

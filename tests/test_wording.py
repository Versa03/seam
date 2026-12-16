"""No overclaiming: banned words never appear in shipped templates or rendered receipts, outside the disclaimer."""
import re
from pathlib import Path

from seam_diff.model import DISCLAIMER

ROOT = Path(__file__).resolve().parent.parent
BANNED = re.compile(r"equivalent|proven|verified|guaranteed", re.IGNORECASE)


def offending_lines(text: str) -> list[str]:
    return [line for line in text.replace(DISCLAIMER, "").splitlines() if BANNED.search(line)]


def test_package_sources_have_no_banned_words():
    hits = {p.name: offending_lines(p.read_text(encoding="utf-8")) for p in (ROOT / "seam_diff").glob("*.py")}
    assert {k: v for k, v in hits.items() if v} == {}


def test_fixture_names_have_no_banned_words():
    names = [p.name for p in (ROOT / "fixtures" / "pairs").iterdir()] if (ROOT / "fixtures" / "pairs").exists() else []
    assert [n for n in names if BANNED.search(n)] == []

"""Every hand-written fixture pair gets its expected verdict through the real pipeline."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tools.fixtures import judge, load_cases, run_cases  # noqa: E402

CASES = load_cases() if (ROOT / "fixtures" / "pairs").exists() else []


@pytest.fixture(scope="module")
def receipt():
    return run_cases(CASES)


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_fixture_verdict(case, receipt):
    assert judge(case, receipt) is None


def test_fixture_receipt_wording(receipt):
    from seam_diff.receipt import to_json, to_markdown
    from tests.test_wording import offending_lines

    assert offending_lines(to_markdown(receipt)) == []
    assert offending_lines(to_json(receipt)) == []

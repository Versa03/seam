"""Tests for the deployed demo website under site/ and .github/workflows/pages.yml."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from seam_diff.model import DISCLAIMER
from seam_diff.receipt import validate_receipt_dict

ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = ROOT / "site"
PAGES_WORKFLOW = ROOT / ".github" / "workflows" / "pages.yml"

BANNED = re.compile(r"equivalent|proven|verified|guaranteed", re.IGNORECASE)
LONG_DASHES = ("\u2014", "\u2013")


def test_site_receipts_json_validates_against_seam_v1():
    data = json.loads((SITE_DIR / "receipts.json").read_text(encoding="utf-8"))
    assert set(data.keys()) == {"pr1", "pr2_initial", "pr2_followup", "pr3"}
    for key, payload in data.items():
        validated = validate_receipt_dict(payload)
        assert validated["repo"] == "Versa03/seam", key
    assert data["pr1"]["totals"]["divergence"] == 1
    assert data["pr2_initial"]["totals"]["no_divergence_found"] == 1
    assert data["pr2_followup"]["totals"]["no_divergence_found"] == 2
    assert data["pr3"]["totals"]["unverifiable"] == 1


@pytest.mark.parametrize(
    "path",
    [
        SITE_DIR / "index.html",
        SITE_DIR / "styles.css",
        SITE_DIR / "app.js",
        PAGES_WORKFLOW,
    ],
)
def test_site_and_pages_workflow_have_no_banned_words_or_long_dashes(path: Path):
    text = path.read_text(encoding="utf-8").replace(DISCLAIMER, "")
    assert [ln for ln in text.splitlines() if BANNED.search(ln)] == []
    assert not any(ch in text for ch in LONG_DASHES)


def test_site_index_contains_disclaimer_and_live_links():
    html = (SITE_DIR / "index.html").read_text(encoding="utf-8")
    assert DISCLAIMER in html
    assert "https://github.com/Versa03/seam" in html
    assert "https://github.com/Versa03/seam/pull/1" in html
    assert "https://github.com/Versa03/seam/pull/2" in html
    assert "https://github.com/Versa03/seam/pull/3" in html
    assert 'src="app.js"' in html
    assert 'href="styles.css"' in html


def test_pages_workflow_deploys_site_directory():
    text = PAGES_WORKFLOW.read_text(encoding="utf-8")
    assert "actions/configure-pages@v5" in text
    assert "actions/upload-pages-artifact@v3" in text
    assert "actions/deploy-pages@v4" in text
    assert "path: site" in text

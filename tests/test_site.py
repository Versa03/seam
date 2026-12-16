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
    assert set(data.keys()) == {"pr1", "pr2_initial", "pr2_followup", "pr3", "resources"}
    for key, payload in data.items():
        validated = validate_receipt_dict(payload)
        assert validated["repo"] == "Versa03/seam", key
    assert data["pr1"]["totals"]["divergence"] == 1
    assert data["pr2_initial"]["totals"]["no_divergence_found"] == 1
    assert data["pr2_followup"]["totals"]["no_divergence_found"] == 2
    assert data["pr3"]["totals"]["unverifiable"] == 1

    resources = data["resources"]
    assert resources["totals"]["no_divergence_found"] == 3
    by_id = {result["id"]: result for result in resources["results"]}
    pairs = by_id["perfkit.py::count_matching_pairs"]["resources"]
    assert pairs["old_opcodes"] is not None
    assert pairs["new_opcodes"] is not None
    assert pairs["new_opcodes"] > pairs["old_opcodes"]
    assert pairs["opcode_ratio"] > 0
    assert pairs["opcode_regression"] is True
    scaling = pairs["scaling"]
    assert len(scaling["sizes"]) >= 5
    assert scaling["old_class"] == "O(n)"
    assert scaling["new_class"] == "O(n^2)"
    assert scaling["old_r_squared"] >= 0.99
    assert scaling["new_r_squared"] >= 0.99
    assert scaling["fit_metric"] == "opcodes"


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


def test_readme_has_no_banned_words_long_dashes_or_local_paths():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    scrubbed = readme.replace(DISCLAIMER, "")
    assert [ln for ln in scrubbed.splitlines() if BANNED.search(ln)] == []
    assert not any(ch in scrubbed for ch in LONG_DASHES)
    assert not re.search(r"[A-Za-z]:\\", readme)
    assert "/Users/" not in readme
    assert "/home/" not in readme


def test_site_app_js_uses_no_innerhtml():
    app_js = (SITE_DIR / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in app_js

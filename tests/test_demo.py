"""Tests for demo/setup_demo.py and demo/sample_pkg/textkit.py."""
from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

from seam_diff.check import run_check
from seam_diff.model import Config, Reason, Verdict

ROOT = Path(__file__).resolve().parent.parent
SETUP_PATH = ROOT / "demo" / "setup_demo.py"
README_PATH = ROOT / "demo" / "README.md"
TEXTKIT_PATH = ROOT / "demo" / "sample_pkg" / "textkit.py"

BANNED = re.compile(r"equivalent|proven|verified|guaranteed", re.IGNORECASE)
LONG_DASHES = ("\u2014", "\u2013")


def _load_setup():
    spec = importlib.util.spec_from_file_location("seam_demo_setup", SETUP_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


setup_demo = _load_setup()
BASE_SRC = TEXTKIT_PATH.read_text(encoding="utf-8")


def _exec_source(src: str, name: str) -> dict:
    namespace = {"__name__": name}
    exec(compile(src, f"<{name}>", "exec"), namespace)
    return namespace


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _build_repo(tmp_path: Path, name: str, *, followup: bool = False) -> Path:
    dest = tmp_path / name
    cmd = [
        sys.executable,
        str(SETUP_PATH),
        "--local-only",
        "--dest",
        str(dest),
        "--source-repo",
        str(ROOT),
    ]
    if followup:
        cmd.append("--followup")
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, result.stderr
    return dest


def _result(receipt, function_id: str):
    matches = [r for r in receipt.results if r.pair.id == function_id]
    assert len(matches) == 1, [r.pair.id for r in receipt.results]
    return matches[0]


def _check(dest: Path, branch: str):
    cfg = Config(
        max_examples=500,
        time_budget_s=20.0,
        job_budget_s=120.0,
        timeout_s=2.0,
        synthesis=False,
    )
    return run_check(dest, "main", branch, seed=1729, cfg=cfg)


def test_transform_divergence_camelize():
    new_src = setup_demo.transform_divergence_camelize(BASE_SRC)
    assert new_src != BASE_SRC
    assert 'text.split("_")' in new_src
    compile(new_src, "<divergence>", "exec")

    old_camelize = _exec_source(BASE_SRC, "old_textkit")["camelize"]
    new_camelize = _exec_source(new_src, "new_textkit")["camelize"]
    for text, upper, expected in [
        ("device_type", True, "DeviceType"),
        ("device_type", False, "deviceType"),
        ("product", True, "Product"),
        ("special_guest", True, "SpecialGuest"),
        ("", True, ""),
    ]:
        assert old_camelize(text, upper) == expected
        assert new_camelize(text, upper) == expected

    assert old_camelize("_") == "_"
    assert new_camelize("_") == ""

    with pytest.raises(ValueError):
        setup_demo.transform_divergence_camelize("def f():\n    pass\n")


def test_transform_clean_ordinal_and_followup():
    clean_src = setup_demo.transform_clean_ordinal(BASE_SRC)
    followed = setup_demo.transform_clean_ordinal_followup(clean_src)
    assert 'return f"{number}{ordinal(number)}"' in followed

    old_ns = _exec_source(BASE_SRC, "old_ord")
    new_ns = _exec_source(followed, "new_ord")
    for value in list(range(-200, 200)) + [1000, 1001, -1021, 111, 112, 113]:
        assert new_ns["ordinal"](value) == old_ns["ordinal"](value)
        assert new_ns["ordinalize"](value) == old_ns["ordinalize"](value)

    with pytest.raises(ValueError):
        setup_demo.transform_clean_ordinal("def ordinal(number: int) -> str:\n    return ''\n")
    with pytest.raises(ValueError):
        setup_demo.transform_clean_ordinal_followup("def ordinalize(number: int) -> str:\n    return ''\n")


def test_transform_impure_register_rule():
    new_src = setup_demo.transform_impure_register_rule(BASE_SRC)
    assert new_src.count("import logging") == 1
    assert new_src.index("import logging") < new_src.index("import re")
    assert "logging.getLogger(__name__).debug(" in new_src
    compile(new_src, "<impure>", "exec")

    with pytest.raises(ValueError):
        setup_demo.transform_impure_register_rule(new_src)
    with pytest.raises(ValueError):
        setup_demo.transform_impure_register_rule("def other():\n    pass\n")


def test_local_only_builds_branches_and_verdicts(tmp_path):
    dest = _build_repo(tmp_path, "demo-repo", followup=False)

    branches = set(_git(dest, "branch", "--format=%(refname:short)").splitlines())
    assert {
        "main",
        setup_demo.DIVERGENCE_BRANCH,
        setup_demo.CLEAN_BRANCH,
        setup_demo.IMPURE_BRANCH,
    } <= branches
    assert _git(dest, "rev-list", "--count", f"main..{setup_demo.DIVERGENCE_BRANCH}") == "1"
    assert _git(dest, "rev-list", "--count", f"main..{setup_demo.CLEAN_BRANCH}") == "1"
    assert _git(dest, "rev-list", "--count", f"main..{setup_demo.IMPURE_BRANCH}") == "1"

    divergence = _check(dest, setup_demo.DIVERGENCE_BRANCH)
    result = _result(divergence, f"{setup_demo.TARGET_RELPATH}::camelize")
    assert result.verdict == Verdict.DIVERGENCE
    assert result.divergence is not None

    clean = _check(dest, setup_demo.CLEAN_BRANCH)
    result = _result(clean, f"{setup_demo.TARGET_RELPATH}::ordinal")
    assert result.verdict == Verdict.NO_DIVERGENCE_FOUND
    skipped = _result(clean, f"{setup_demo.TARGET_RELPATH}::ordinalize")
    assert skipped.pair.status == "skipped"

    impure = _check(dest, setup_demo.IMPURE_BRANCH)
    result = _result(impure, f"{setup_demo.TARGET_RELPATH}::register_rule")
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.IO_STATIC


def test_local_only_followup_commit_updates_clean_branch(tmp_path):
    dest = _build_repo(tmp_path, "demo-followup", followup=True)
    assert _git(dest, "rev-list", "--count", f"main..{setup_demo.CLEAN_BRANCH}") == "2"

    clean = _check(dest, setup_demo.CLEAN_BRANCH)
    assert _result(clean, f"{setup_demo.TARGET_RELPATH}::ordinal").verdict == Verdict.NO_DIVERGENCE_FOUND
    assert _result(clean, f"{setup_demo.TARGET_RELPATH}::ordinalize").verdict == Verdict.NO_DIVERGENCE_FOUND


def test_pr_specs_and_invalid_repo_validation():
    specs = setup_demo._pr_specs(True)
    assert [spec[0] for spec in specs] == [
        setup_demo.DIVERGENCE_BRANCH,
        setup_demo.CLEAN_BRANCH,
        setup_demo.IMPURE_BRANCH,
    ]
    for _, title, body in specs:
        text = title + "\n" + body
        assert BANNED.findall(text) == []
        assert not any(ch in text for ch in LONG_DASHES)

    for bad_repo in ("noslash", "-bad/repo", "owner/-bad", "a/b c", "/name"):
        with pytest.raises(ValueError, match="OWNER/NAME"):
            setup_demo.push_demo(bad_repo)


@pytest.mark.parametrize("path", [SETUP_PATH, README_PATH, TEXTKIT_PATH])
def test_demo_files_avoid_banned_words_and_long_dashes(path):
    text = path.read_text(encoding="utf-8")
    assert BANNED.findall(text) == []
    assert not any(ch in text for ch in LONG_DASHES)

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
ACTION_DIR = ROOT / "action"

BANNED = re.compile(r"equivalent|proven|verified|guaranteed", re.IGNORECASE)
LONG_DASHES = ("\u2014", "\u2013")

SYNTHETIC_INFLECTION = r'''import re
import unicodedata
import typing

PLURALS: typing.List[typing.Tuple[str, str]] = []
SINGULARS: typing.List[typing.Tuple[str, str]] = []
UNCOUNTABLES: typing.Set[str] = {"fish"}


def camelize(string: str, uppercase_first_letter: bool = True) -> str:
    """
    Convert strings to CamelCase.
    """
    if uppercase_first_letter:
        return re.sub(r"(?:^|_)(.)", lambda m: m.group(1).upper(), string)
    else:
        return string[:1].lower() + camelize(string)[1:]


def _irregular(singular: str, plural: str) -> None:
    """
    Add a rule for an irregular word.
    """
    if singular[0].upper() == plural[0].upper():
        PLURALS.insert(0, (singular, plural))
    else:
        SINGULARS.insert(0, (plural, singular))


def ordinal(number: int) -> str:
    """
    Return the suffix for a number.
    """
    number = abs(int(number))
    if number % 100 in (11, 12, 13):
        return "th"
    else:
        return {
            1: "st",
            2: "nd",
            3: "rd",
        }.get(number % 10, "th")


def ordinalize(number: int) -> str:
    """
    Turn a number into an ordinal string.
    """
    return "{}{}".format(number, ordinal(number))


def transliterate(string: str) -> str:
    normalized = unicodedata.normalize('NFKD', string)
    return normalized.encode('ascii', 'ignore').decode('ascii')


def parameterize(string: str, separator: str = '-') -> str:
    """
    Replace special characters in a string.
    """
    string = transliterate(string)
    # Turn unwanted chars into the separator
    string = re.sub(r"(?i)[^a-z0-9\-_]+", lambda match: separator, string)
    if separator:
        re_sep = re.escape(separator)
        # No more than one of the separator in a row.
        string = re.sub(r'%s{2,}' % re_sep, lambda match: separator, string)
        # Remove leading/trailing separator.
        string = re.sub(r"(?i)^{sep}|{sep}$".format(sep=re_sep), '', string)

    return string.lower()


_irregular('person', 'people')
'''


def _load_setup():
    spec = importlib.util.spec_from_file_location("seam_demo_setup", SETUP_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


setup_demo = _load_setup()


def _exec_source(src: str, name: str) -> dict:
    namespace = {"__name__": name}
    exec(compile(src, f"<{name}>", "exec"), namespace)
    return namespace


def _write_synthetic_source(root: Path) -> Path:
    package = root / "inflection"
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text(
        SYNTHETIC_INFLECTION, encoding="utf-8", newline="\n"
    )
    return root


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
    source = _write_synthetic_source(tmp_path / f"{name}-source")
    dest = tmp_path / name
    cmd = [
        sys.executable,
        str(SETUP_PATH),
        "--local-only",
        "--dest",
        str(dest),
        "--source-repo",
        str(source),
        "--action-dir",
        str(ACTION_DIR),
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


def test_constants_and_demo_config():
    assert setup_demo.UPSTREAM_URL == "https://github.com/jpvanhal/inflection.git"
    assert setup_demo.UPSTREAM_COMMIT == "1d1699df2a988bc3038326d1663ee2510df33a69"
    assert "fail_on_divergence = true" in setup_demo.DEMO_SEAM_TOML


def test_transform_divergence_camelize():
    new_src = setup_demo.transform_divergence_camelize(SYNTHETIC_INFLECTION)
    assert new_src != SYNTHETIC_INFLECTION
    assert 'string.split("_")' in new_src
    compile(new_src, "<divergence>", "exec")

    old_ns = _exec_source(SYNTHETIC_INFLECTION, "old_inflection")
    new_ns = _exec_source(new_src, "new_inflection")
    old_camelize = old_ns["camelize"]
    new_camelize = new_ns["camelize"]

    same_cases = [
        ("device_type", True, "DeviceType"),
        ("device_type", False, "deviceType"),
        ("product", True, "Product"),
        ("special_guest", True, "SpecialGuest"),
        ("", True, ""),
    ]
    for text, upper, expected in same_cases:
        assert old_camelize(text, upper) == expected
        assert new_camelize(text, upper) == expected

    assert old_camelize("_") == "_"
    assert new_camelize("_") == ""
    assert old_camelize("a_") == "A_"
    assert new_camelize("a_") == "A"

    with pytest.raises(ValueError):
        setup_demo.transform_divergence_camelize("def f():\n    pass\n")


def test_transform_clean_ordinal_is_behavior_preserving():
    new_src = setup_demo.transform_clean_ordinal(SYNTHETIC_INFLECTION)
    assert new_src != SYNTHETIC_INFLECTION
    assert "last_two" in new_src
    assert "suffixes" in new_src
    compile(new_src, "<clean_ordinal>", "exec")

    old_ordinal = _exec_source(SYNTHETIC_INFLECTION, "old_ordinal")["ordinal"]
    new_ordinal = _exec_source(new_src, "new_ordinal")["ordinal"]
    values = list(range(-1030, 1030)) + [1000, 1001, -1021, 111, 112, 113]
    for value in values:
        assert new_ordinal(value) == old_ordinal(value)

    with pytest.raises(ValueError):
        setup_demo.transform_clean_ordinal("def ordinal(number: int) -> str:\n    return ''\n")


def test_transform_clean_ordinal_followup_is_behavior_preserving():
    clean_src = setup_demo.transform_clean_ordinal(SYNTHETIC_INFLECTION)
    followed = setup_demo.transform_clean_ordinal_followup(clean_src)
    assert followed != clean_src
    assert 'return f"{number}{ordinal(number)}"' in followed
    compile(followed, "<clean_ordinal_followup>", "exec")

    old_ordinalize = _exec_source(SYNTHETIC_INFLECTION, "old_ordinalize")["ordinalize"]
    new_ordinalize = _exec_source(followed, "new_ordinalize")["ordinalize"]
    values = list(range(-1030, 1030)) + [1000, 1001, -1021, 111, 112, 113]
    for value in values:
        assert new_ordinalize(value) == old_ordinalize(value)

    with pytest.raises(ValueError):
        setup_demo.transform_clean_ordinal_followup("def ordinalize(number: int) -> str:\n    return ''\n")


def test_transform_impure_irregular():
    new_src = setup_demo.transform_impure_irregular(SYNTHETIC_INFLECTION)
    assert new_src.count("import logging") == 1
    assert new_src.index("import logging") < new_src.index("import re")
    assert "logging.getLogger(__name__).debug(" in new_src
    assert '"registering irregular %s -> %s", singular, plural' in new_src
    compile(new_src, "<impure_irregular>", "exec")

    old_ns = _exec_source(SYNTHETIC_INFLECTION, "old_irregular")
    new_ns = _exec_source(new_src, "new_irregular")
    assert new_ns["PLURALS"] == old_ns["PLURALS"]
    assert new_ns["SINGULARS"] == old_ns["SINGULARS"]
    assert new_ns["UNCOUNTABLES"] == old_ns["UNCOUNTABLES"]

    already = "import logging\n" + SYNTHETIC_INFLECTION
    again = setup_demo.transform_impure_irregular(already)
    assert again.count("import logging") == 1
    with pytest.raises(ValueError):
        setup_demo.transform_impure_irregular(new_src)
    with pytest.raises(ValueError):
        setup_demo.transform_impure_irregular("def _other(x):\n    return x\n")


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

    assert (dest / "seam.toml").read_text(encoding="utf-8") == setup_demo.DEMO_SEAM_TOML
    for name in ("seam-check.yml", "seam-publish.yml"):
        workflow = dest / ".github" / "workflows" / name
        assert workflow.is_file()
        assert workflow.read_text(encoding="utf-8") == (ACTION_DIR / name).read_text(encoding="utf-8")

    divergence = _check(dest, setup_demo.DIVERGENCE_BRANCH)
    result = _result(divergence, "inflection/__init__.py::camelize")
    assert result.verdict == Verdict.DIVERGENCE
    assert result.reason is None
    assert result.divergence is not None

    clean = _check(dest, setup_demo.CLEAN_BRANCH)
    result = _result(clean, "inflection/__init__.py::ordinal")
    assert result.verdict == Verdict.NO_DIVERGENCE_FOUND
    assert result.reason is None
    skipped = _result(clean, "inflection/__init__.py::ordinalize")
    assert skipped.pair.status == "skipped"
    assert skipped.verdict is None

    impure = _check(dest, setup_demo.IMPURE_BRANCH)
    result = _result(impure, "inflection/__init__.py::_irregular")
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.IO_STATIC


def test_local_only_followup_commit_updates_clean_branch(tmp_path):
    dest = _build_repo(tmp_path, "demo-followup", followup=True)

    assert _git(dest, "rev-list", "--count", f"main..{setup_demo.CLEAN_BRANCH}") == "2"
    assert _git(dest, "log", "-1", "--format=%s", setup_demo.CLEAN_BRANCH) == (
        "refactor: use f-string in ordinalize"
    )

    clean = _check(dest, setup_demo.CLEAN_BRANCH)
    ordinal = _result(clean, "inflection/__init__.py::ordinal")
    assert ordinal.verdict == Verdict.NO_DIVERGENCE_FOUND
    ordinalize = _result(clean, "inflection/__init__.py::ordinalize")
    assert ordinalize.verdict == Verdict.NO_DIVERGENCE_FOUND
    assert ordinalize.reason is None


def test_pr_specs_have_expected_titles_and_wording():
    specs = setup_demo._pr_specs(True)
    assert [spec[0] for spec in specs] == [
        setup_demo.DIVERGENCE_BRANCH,
        setup_demo.CLEAN_BRANCH,
        setup_demo.IMPURE_BRANCH,
    ]
    assert [spec[1] for spec in specs] == [
        "refactor: replace regex in camelize with split",
        "refactor: clarify ordinal suffix lookup",
        "refactor: log irregular inflection registrations",
    ]
    for _, title, body in specs:
        text = title + "\n" + body
        assert BANNED.findall(text) == []
        assert not any(ch in text for ch in LONG_DASHES)


@pytest.mark.parametrize("bad_repo", ["noslash", "-bad/repo", "owner/-bad", "a/b c", "/name"])
def test_push_demo_rejects_invalid_repo(bad_repo):
    with pytest.raises(ValueError, match="OWNER/NAME"):
        setup_demo.push_demo(bad_repo)


@pytest.mark.parametrize("path", [SETUP_PATH, README_PATH])
def test_demo_files_avoid_banned_words_and_long_dashes(path):
    text = path.read_text(encoding="utf-8")
    assert BANNED.findall(text) == []
    assert not any(ch in text for ch in LONG_DASHES)

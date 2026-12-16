"""Build the Seam demo repository from pinned inflection source.

The demo stores only the pinned commit URL and targeted transform functions. It
does not vendor third-party source code into this repository.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

UPSTREAM_URL = "https://github.com/jpvanhal/inflection.git"
UPSTREAM_COMMIT = "1d1699df2a988bc3038326d1663ee2510df33a69"

DEMO_SEAM_TOML = """# Demo configuration: a divergence fails the publish check run.
fail_on_divergence = true
"""

DIVERGENCE_BRANCH = "demo/divergence-parameterize"
CLEAN_BRANCH = "demo/clean-ordinal"
IMPURE_BRANCH = "demo/impure-irregular"

_OLD_PARAMETERIZE_BLOCK = r'''    # Turn unwanted chars into the separator
    string = re.sub(r"(?i)[^a-z0-9\-_]+", lambda match: separator, string)
    if separator:
        re_sep = re.escape(separator)
        # No more than one of the separator in a row.
        string = re.sub(r'%s{2,}' % re_sep, lambda match: separator, string)
        # Remove leading/trailing separator.
        string = re.sub(r"(?i)^{sep}|{sep}$".format(sep=re_sep), '', string)
'''

_NEW_PARAMETERIZE_BLOCK = r'''    replacement = separator.replace("\\", "\\\\")
    # Turn unwanted chars into the separator
    string = re.sub(r"(?i)[^a-z0-9\-_]+", replacement, string)
    if separator:
        re_sep = re.escape(separator)
        # No more than one of the separator in a row.
        string = re.sub(r'%s{2,}' % re_sep, replacement, string)
        # Remove leading/trailing separator.
        if len(separator) == 1 or separator.isalpha():
            string = string.strip(separator)
        else:
            string = re.sub(r"(?i)^{sep}|{sep}$".format(sep=re_sep), '', string)
'''

_OLD_ORDINAL_BLOCK = '''    number = abs(int(number))
    if number % 100 in (11, 12, 13):
        return "th"
    else:
        return {
            1: "st",
            2: "nd",
            3: "rd",
        }.get(number % 10, "th")
'''

_NEW_ORDINAL_BLOCK = '''    n = abs(int(number))
    last_two = n % 100
    if 11 <= last_two <= 13:
        return "th"
    suffixes = {1: "st", 2: "nd", 3: "rd"}
    return suffixes.get(n % 10, "th")
'''

_OLD_ORDINALIZE_LINE = '''    return "{}{}".format(number, ordinal(number))
'''

_NEW_ORDINALIZE_LINE = '''    return f"{number}{ordinal(number)}"
'''

_IRREGULAR_DEF = "def _irregular(singular: str, plural: str) -> None:\n"
_IRREGULAR_LOG_LINE = (
    '    logging.getLogger(__name__).debug('
    '"registering irregular %s -> %s", singular, plural)\n'
)


def _replace_once(src: str, old: str, new: str, label: str) -> str:
    if old not in src:
        raise ValueError(f"target pattern not found: {label}")
    return src.replace(old, new, 1)


def transform_divergence_parameterize(src: str) -> str:
    """Refactor parameterize to pass separator as a replacement and use strip."""
    return _replace_once(
        src,
        _OLD_PARAMETERIZE_BLOCK,
        _NEW_PARAMETERIZE_BLOCK,
        "parameterize body",
    )


def transform_clean_ordinal(src: str) -> str:
    """Refactor ordinal suffix lookup without changing behavior."""
    return _replace_once(
        src,
        _OLD_ORDINAL_BLOCK,
        _NEW_ORDINAL_BLOCK,
        "ordinal body",
    )


def transform_clean_ordinal_followup(src: str) -> str:
    """Refactor ordinalize to use an f-string without changing behavior."""
    return _replace_once(
        src,
        _OLD_ORDINALIZE_LINE,
        _NEW_ORDINALIZE_LINE,
        "ordinalize return",
    )


def transform_impure_irregular(src: str) -> str:
    """Add a logging call to _irregular and an import logging line."""
    if _IRREGULAR_DEF not in src:
        raise ValueError("target pattern not found: _irregular definition")
    if "logging.getLogger(__name__).debug" in src:
        raise ValueError("target pattern already transformed: _irregular logging")
    lines = src.splitlines(keepends=True)
    if not any(line.strip() == "import logging" for line in lines):
        inserted = False
        for index, line in enumerate(lines):
            if line.strip() == "import re":
                lines.insert(index + 1, "import logging\n")
                inserted = True
                break
        if not inserted:
            lines.insert(0, "import logging\n")
        src = "".join(lines)
    lines = src.splitlines(keepends=True)
    def_index = next(
        i for i, line in enumerate(lines) if line == _IRREGULAR_DEF
    )
    insert_at = def_index + 1
    if insert_at < len(lines):
        stripped = lines[insert_at].lstrip()
        if stripped.startswith('"""') or stripped.startswith("'''"):
            quote = stripped[:3]
            if stripped.count(quote) >= 2 and len(stripped.strip()) > 3:
                insert_at += 1
            else:
                cursor = insert_at + 1
                while cursor < len(lines) and quote not in lines[cursor]:
                    cursor += 1
                if cursor >= len(lines):
                    raise ValueError("target pattern not found: _irregular docstring end")
                insert_at = cursor + 1
    lines.insert(insert_at, _IRREGULAR_LOG_LINE)
    return "".join(lines)


def _run(cmd: list[str], *, check: bool = True, cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GH_PROMPT_DISABLED", "1")
    result = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"command failed ({cmd[0]}): {detail}")
    return result


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return _run(["git", "-C", str(repo), *args], check=check)


def _commit(repo: Path, message: str) -> str:
    _git(
        repo,
        "-c", "user.name=Seam Demo",
        "-c", "user.email=demo@example.invalid",
        "commit", "--quiet", "-m", message,
    )
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _default_action_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "action"


def build_local_repo(
    dest: Path,
    *,
    source_repo: Path | None = None,
    action_dir: Path | None = None,
    followup: bool = False,
) -> dict[str, str]:
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise RuntimeError(f"destination exists and is not empty: {dest}")
    if not dest.exists():
        dest.mkdir(parents=True)

    if source_repo is not None:
        source_repo = Path(source_repo)
        if not source_repo.is_dir():
            raise FileNotFoundError(f"source repository not found: {source_repo}")
        ignore = shutil.ignore_patterns(
            ".git",
            "__pycache__",
            "*.pyc",
            ".pytest_cache",
            ".seam-cache",
            ".seam-out",
            "*.egg-info",
        )
        shutil.copytree(source_repo, dest, dirs_exist_ok=True, ignore=ignore)
        _git(dest, "init", "--quiet", "-b", "main")
        _git(dest, "add", "-A")
        _commit(dest, "chore: import pinned inflection source")
    else:
        _run(["git", "clone", "--quiet", "--", UPSTREAM_URL, str(dest)])
        _git(dest, "checkout", "--quiet", "-B", "main", UPSTREAM_COMMIT)

    actions = Path(action_dir) if action_dir is not None else _default_action_dir()
    check_yml = actions / "seam-check.yml"
    publish_yml = actions / "seam-publish.yml"
    if not check_yml.is_file() or not publish_yml.is_file():
        raise FileNotFoundError(f"action templates not found in {actions}")

    (dest / "seam.toml").write_text(DEMO_SEAM_TOML, encoding="utf-8", newline="\n")
    workflows = dest / ".github" / "workflows"
    workflows.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(check_yml, workflows / "seam-check.yml")
    shutil.copyfile(publish_yml, workflows / "seam-publish.yml")
    _git(
        dest,
        "add",
        "seam.toml",
        ".github/workflows/seam-check.yml",
        ".github/workflows/seam-publish.yml",
    )
    _commit(dest, "chore: add Seam config and workflows")

    target = dest / "inflection" / "__init__.py"
    if not target.is_file():
        raise FileNotFoundError(f"target source file not found: {target}")

    def apply_transform(transform, message: str) -> str:
        text = target.read_text(encoding="utf-8")
        target.write_text(transform(text), encoding="utf-8", newline="\n")
        _git(dest, "add", "inflection/__init__.py")
        return _commit(dest, message)

    branches: dict[str, str] = {}

    _git(dest, "checkout", "--quiet", "-B", DIVERGENCE_BRANCH, "main")
    branches[DIVERGENCE_BRANCH] = apply_transform(
        transform_divergence_parameterize,
        "refactor: simplify parameterize regex handling",
    )

    _git(dest, "checkout", "--quiet", "-B", CLEAN_BRANCH, "main")
    branches[CLEAN_BRANCH] = apply_transform(
        transform_clean_ordinal,
        "refactor: clarify ordinal suffix lookup",
    )
    if followup:
        branches[CLEAN_BRANCH] = apply_transform(
            transform_clean_ordinal_followup,
            "refactor: use f-string in ordinalize",
        )

    _git(dest, "checkout", "--quiet", "-B", IMPURE_BRANCH, "main")
    branches[IMPURE_BRANCH] = apply_transform(
        transform_impure_irregular,
        "refactor: log irregular inflection registrations",
    )

    _git(dest, "checkout", "--quiet", "main")
    return branches


def _pr_specs(followup: bool) -> list[tuple[str, str, str]]:
    clean_body = (
        "Refactors `ordinal` in `inflection/__init__.py`.\n\n"
        "Expected Seam verdict: `NO DIVERGENCE FOUND`."
    )
    if followup:
        clean_body += (
            "\n\nIncludes a follow-up commit that refactors `ordinalize`. "
            "Pushing it updates the sticky receipt comment in place."
        )
    return [
        (
            DIVERGENCE_BRANCH,
            "refactor: simplify parameterize regex handling",
            (
                "Refactors `parameterize` in `inflection/__init__.py`.\n\n"
                "Expected Seam verdict: `DIVERGENCE`. The pull request passes "
                "the library test suite and changes how an alphabetic "
                "separator is trimmed at the edges of the result."
            ),
        ),
        (
            CLEAN_BRANCH,
            "refactor: clarify ordinal suffix lookup",
            clean_body,
        ),
        (
            IMPURE_BRANCH,
            "refactor: log irregular inflection registrations",
            (
                "Adds a `logging` debug call to `_irregular` in "
                "`inflection/__init__.py`.\n\n"
                "Expected Seam verdict: `UNVERIFIABLE` (`io_static`)."
            ),
        ),
    ]


def _gh(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    return _run(["gh", *args], check=check)


def _ensure_label(repo: str) -> None:
    result = _gh(
        ["label", "list", "--repo", repo, "--search", "refactor", "--limit", "100", "--json", "name"],
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"gh label list failed: {detail}")
    try:
        labels = json.loads(result.stdout or "[]")
    except ValueError as exc:
        raise RuntimeError("gh label list returned invalid JSON") from exc
    names = {str(item.get("name", "")).lower() for item in labels if isinstance(item, dict)}
    if "refactor" in names:
        return
    created = _gh(
        [
            "label", "create", "refactor",
            "--repo", repo,
            "--color", "1D76DB",
            "--description", "Refactor pull request",
        ],
        check=False,
    )
    if created.returncode != 0:
        text = (created.stderr + created.stdout).lower()
        if "already exists" not in text:
            detail = (created.stderr or created.stdout).strip()
            raise RuntimeError(f"gh label create failed: {detail}")


def _ensure_pr(repo: str, branch: str, title: str, body: str, *, reset: bool) -> str:
    listed = _gh(
        [
            "pr", "list",
            "--repo", repo,
            "--state", "open",
            "--head", branch,
            "--limit", "20",
            "--json", "number,url,headRefName",
        ],
        check=False,
    )
    if listed.returncode != 0:
        detail = (listed.stderr or listed.stdout).strip()
        raise RuntimeError(f"gh pr list failed: {detail}")
    try:
        prs = json.loads(listed.stdout or "[]")
    except ValueError as exc:
        raise RuntimeError("gh pr list returned invalid JSON") from exc
    prs = [p for p in prs if isinstance(p, dict) and p.get("headRefName") == branch]

    if prs and reset:
        for pr in prs:
            closed = _gh(
                ["pr", "close", str(pr["number"]), "--repo", repo],
                check=False,
            )
            if closed.returncode != 0:
                detail = (closed.stderr or closed.stdout).strip()
                raise RuntimeError(f"gh pr close failed: {detail}")
        prs = []

    if prs:
        number = str(prs[0]["number"])
        edited = _gh(
            [
                "pr", "edit", number,
                "--repo", repo,
                "--title", title,
                "--body", body,
                "--add-label", "refactor",
            ],
            check=False,
        )
        if edited.returncode != 0:
            detail = (edited.stderr or edited.stdout).strip()
            raise RuntimeError(f"gh pr edit failed: {detail}")
        return str(prs[0].get("url", ""))

    created = _gh(
        [
            "pr", "create",
            "--repo", repo,
            "--base", "main",
            "--head", branch,
            "--title", title,
            "--body", body,
            "--label", "refactor",
        ],
        check=False,
    )
    if created.returncode != 0:
        detail = (created.stderr or created.stdout).strip()
        raise RuntimeError(f"gh pr create failed: {detail}")
    return created.stdout.strip()


def push_demo(
    repo: str,
    *,
    source_repo: Path | None = None,
    action_dir: Path | None = None,
    followup: bool = False,
    reset_prs: bool = False,
) -> dict[str, object]:
    repo = repo.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", repo):
        raise ValueError("--repo must be OWNER/NAME")
    with tempfile.TemporaryDirectory(prefix="seam-demo-") as tmp:
        dest = Path(tmp) / "repo"
        branches = build_local_repo(
            dest,
            source_repo=source_repo,
            action_dir=action_dir,
            followup=followup,
        )
        url = f"https://github.com/{repo}.git"
        _git(dest, "push", "--force", url, "main")
        for branch in branches:
            _git(dest, "push", "--force", url, branch)
        _ensure_label(repo)
        prs = {}
        for branch, title, body in _pr_specs(followup):
            prs[branch] = _ensure_pr(repo, branch, title, body, reset=reset_prs)
        return {"repo": repo, "branches": branches, "prs": prs}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build the Seam demo repository locally or on GitHub."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--local-only",
        action="store_true",
        help="Build the demo repository at --dest without pushing.",
    )
    mode.add_argument(
        "--push",
        action="store_true",
        help="Build the demo repository and push it to GitHub.",
    )
    parser.add_argument("--dest", type=Path, help="Destination path for --local-only.")
    parser.add_argument("--repo", help="GitHub repository in OWNER/NAME form for --push.")
    parser.add_argument(
        "--source-repo",
        type=Path,
        help="Local source tree to copy instead of cloning UPSTREAM_URL.",
    )
    parser.add_argument(
        "--action-dir",
        type=Path,
        help="Directory holding seam-check.yml and seam-publish.yml.",
    )
    parser.add_argument(
        "--followup",
        action="store_true",
        help="Add the second commit on demo/clean-ordinal.",
    )
    parser.add_argument(
        "--reset-prs",
        action="store_true",
        help="Close existing open demo pull requests before creating new ones.",
    )
    args = parser.parse_args(argv)

    try:
        if args.local_only:
            if args.dest is None:
                parser.error("--local-only requires --dest")
            branches = build_local_repo(
                args.dest,
                source_repo=args.source_repo,
                action_dir=args.action_dir,
                followup=args.followup,
            )
            print(f"built {args.dest}")
            for branch, sha in branches.items():
                print(f"{branch} {sha}")
            return 0
        if not args.repo:
            parser.error("--push requires --repo OWNER/NAME")
        result = push_demo(
            args.repo,
            source_repo=args.source_repo,
            action_dir=args.action_dir,
            followup=args.followup,
            reset_prs=args.reset_prs,
        )
        print(f"pushed {result['repo']}")
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

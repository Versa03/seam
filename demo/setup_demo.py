"""Create or reset the three live Seam demo pull requests on a single repository.

The demo targets synthetic functions in ``demo/sample_pkg/textkit.py`` so no
third-party code is vendored into the repository.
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

TARGET_RELPATH = "demo/sample_pkg/textkit.py"

DIVERGENCE_BRANCH = "demo/divergence-camelize"
CLEAN_BRANCH = "demo/clean-ordinal"
IMPURE_BRANCH = "demo/impure-register-rule"

_OLD_CAMELIZE_BLOCK = '''    if uppercase_first_letter:
        return re.sub(r"(?:^|_)(.)", lambda match: match.group(1).upper(), text)
    return text[:1].lower() + camelize(text)[1:]
'''

_NEW_CAMELIZE_BLOCK = '''    camel = "".join(part[:1].upper() + part[1:] for part in text.split("_"))
    if uppercase_first_letter:
        return camel
    return camel[:1].lower() + camel[1:]
'''

_OLD_ORDINAL_BLOCK = '''    value = abs(int(number))
    if value % 100 in (11, 12, 13):
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")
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

_REGISTER_DEF = "def register_rule(singular: str, plural: str) -> None:\n"
_REGISTER_LOG_LINE = (
    '    logging.getLogger(__name__).debug(\n'
    '        "registering rule %s -> %s", singular, plural\n'
    '    )\n'
)


def _replace_once(src: str, old: str, new: str, label: str) -> str:
    if old not in src:
        raise ValueError(f"target pattern not found: {label}")
    return src.replace(old, new, 1)


def transform_divergence_camelize(src: str) -> str:
    """Refactor camelize to split on underscores instead of using a regex."""
    return _replace_once(src, _OLD_CAMELIZE_BLOCK, _NEW_CAMELIZE_BLOCK, "camelize body")


def transform_clean_ordinal(src: str) -> str:
    """Refactor ordinal suffix lookup without changing behavior."""
    return _replace_once(src, _OLD_ORDINAL_BLOCK, _NEW_ORDINAL_BLOCK, "ordinal body")


def transform_clean_ordinal_followup(src: str) -> str:
    """Refactor ordinalize to use an f-string without changing behavior."""
    return _replace_once(src, _OLD_ORDINALIZE_LINE, _NEW_ORDINALIZE_LINE, "ordinalize return")


def transform_impure_register_rule(src: str) -> str:
    """Add a logging debug call to register_rule and an import logging line."""
    if _REGISTER_DEF not in src:
        raise ValueError("target pattern not found: register_rule definition")
    if "logging.getLogger(__name__).debug" in src:
        raise ValueError("target pattern already transformed: register_rule logging")
    lines = src.splitlines(keepends=True)
    if not any(line.strip() == "import logging" for line in lines):
        inserted = False
        for index, line in enumerate(lines):
            if line.strip() == "import re":
                lines.insert(index, "import logging\n")
                inserted = True
                break
        if not inserted:
            lines.insert(0, "import logging\n")
        src = "".join(lines)
    lines = src.splitlines(keepends=True)
    def_index = next(i for i, line in enumerate(lines) if line == _REGISTER_DEF)
    insert_at = def_index + 1
    if insert_at < len(lines):
        stripped = lines[insert_at].lstrip()
        if stripped.startswith('"""') or stripped.startswith("'''"):
            quote = stripped[:3]
            if stripped.count(quote) >= 2 and len(stripped.rstrip()) >= 6:
                insert_at += 1
            else:
                insert_at += 1
                while insert_at < len(lines):
                    if quote in lines[insert_at]:
                        insert_at += 1
                        break
                    insert_at += 1
    lines.insert(insert_at, _REGISTER_LOG_LINE)
    return "".join(lines)


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GH_PROMPT_DISABLED"] = "1"
    return env


def _run(
    args: list[str],
    *,
    cwd: Path | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_subprocess_env(),
        check=check,
    )


def _git(repo: Path, *args: str) -> str:
    result = _run(["git", "-C", str(repo), *args], check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"git {' '.join(args)} failed: {detail}")
    return result.stdout.strip()


def _commit(repo: Path, message: str) -> str:
    _git(
        repo,
        "-c", "user.name=Seam Demo",
        "-c", "user.email=seam-demo@example.invalid",
        "commit", "-q", "-m", message,
    )
    return _git(repo, "rev-parse", "HEAD")


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _pr_specs(followup: bool) -> list[tuple[str, str, str]]:
    clean_body = (
        f"Refactors `ordinal` in `{TARGET_RELPATH}`.\n\n"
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
            "refactor: replace regex in camelize with split",
            (
                f"Refactors `camelize` in `{TARGET_RELPATH}` to split on "
                "underscores instead of using a regular expression.\n\n"
                "Expected Seam verdict: `DIVERGENCE`. All unit tests pass, "
                "while Seam catches a shrunk counterexample on `'_'`."
            ),
        ),
        (
            CLEAN_BRANCH,
            "refactor: clarify ordinal suffix lookup",
            clean_body,
        ),
        (
            IMPURE_BRANCH,
            "refactor: log irregular rule registrations",
            (
                f"Adds a `logging` debug call to `register_rule` in `{TARGET_RELPATH}`.\n\n"
                "Expected Seam verdict: `UNVERIFIABLE` (`io_static`)."
            ),
        ),
    ]


def build_local_repo(
    dest: Path,
    *,
    source_repo: Path | None = None,
    followup: bool = False,
) -> dict[str, str]:
    """Create a local git repo from source_repo with the three demo branches off main."""
    src = Path(source_repo).resolve() if source_repo is not None else _default_repo_root()
    target_src = src / TARGET_RELPATH
    if not target_src.is_file():
        raise FileNotFoundError(f"target source file not found: {target_src}")

    dest = Path(dest).resolve()
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)

    _git(dest, "init", "-q", "-b", "main")
    for rel in ("demo/__init__.py", "demo/sample_pkg/__init__.py", TARGET_RELPATH):
        origin = src / rel
        if origin.is_file():
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(origin, out)
    seam_toml = src / "seam.toml"
    if seam_toml.is_file():
        shutil.copyfile(seam_toml, dest / "seam.toml")
    _git(dest, "add", "-A")
    _commit(dest, "chore: seed synthetic demo package")

    return _create_demo_branches(dest, base_ref="main", followup=followup)


def _create_demo_branches(
    repo: Path,
    *,
    base_ref: str,
    followup: bool,
) -> dict[str, str]:
    target = repo / TARGET_RELPATH
    if not target.is_file():
        raise FileNotFoundError(f"target source file not found: {target}")

    def apply_transform(transform, message: str) -> str:
        text = target.read_text(encoding="utf-8")
        target.write_text(transform(text), encoding="utf-8", newline="\n")
        _git(repo, "add", TARGET_RELPATH)
        return _commit(repo, message)

    branches: dict[str, str] = {}

    _git(repo, "checkout", "--quiet", "-B", DIVERGENCE_BRANCH, base_ref)
    branches[DIVERGENCE_BRANCH] = apply_transform(
        transform_divergence_camelize,
        "refactor: replace regex in camelize with split",
    )

    _git(repo, "checkout", "--quiet", "-B", CLEAN_BRANCH, base_ref)
    branches[CLEAN_BRANCH] = apply_transform(
        transform_clean_ordinal,
        "refactor: clarify ordinal suffix lookup",
    )
    if followup:
        branches[CLEAN_BRANCH] = apply_transform(
            transform_clean_ordinal_followup,
            "refactor: use f-string in ordinalize",
        )

    _git(repo, "checkout", "--quiet", "-B", IMPURE_BRANCH, base_ref)
    branches[IMPURE_BRANCH] = apply_transform(
        transform_impure_register_rule,
        "refactor: log irregular rule registrations",
    )

    _git(repo, "checkout", "--quiet", base_ref)
    return branches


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
    labels = json.loads(result.stdout or "[]")
    names = {str(item.get("name", "")).lower() for item in labels if isinstance(item, dict)}
    if "refactor" in names:
        return
    created = _gh(
        [
            "label", "create", "refactor",
            "--repo", repo,
            "--description", "Behavior-preserving refactor checked by Seam",
            "--color", "0E8A16",
        ],
        check=False,
    )
    if created.returncode != 0:
        detail = (created.stderr or created.stdout).strip()
        raise RuntimeError(f"gh label create failed: {detail}")


def _list_open_prs(repo: str, branch: str) -> list[dict]:
    result = _gh(
        ["pr", "list", "--repo", repo, "--head", branch, "--state", "open", "--json", "number,url"],
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"gh pr list failed: {detail}")
    return json.loads(result.stdout or "[]")


def _ensure_pr(repo: str, branch: str, title: str, body: str, *, reset: bool) -> str:
    existing = _list_open_prs(repo, branch)
    if reset and existing:
        for pr in existing:
            closed = _gh(["pr", "close", str(pr["number"]), "--repo", repo], check=False)
            if closed.returncode != 0:
                detail = (closed.stderr or closed.stdout).strip()
                raise RuntimeError(f"gh pr close failed: {detail}")
        existing = []
    if existing:
        number = str(existing[0]["number"])
        edited = _gh(
            ["pr", "edit", number, "--repo", repo, "--title", title, "--body", body, "--add-label", "refactor"],
            check=False,
        )
        if edited.returncode != 0:
            detail = (edited.stderr or edited.stdout).strip()
            raise RuntimeError(f"gh pr edit failed: {detail}")
        return str(existing[0].get("url", number))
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
    followup: bool = False,
    reset_prs: bool = False,
    only_followup: bool = False,
) -> dict[str, object]:
    """Push the three demo branches to OWNER/NAME off origin/main and open or update PRs."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", repo):
        raise ValueError("--repo must be OWNER/NAME")
    url = f"https://github.com/{repo}.git"
    with tempfile.TemporaryDirectory(prefix="seam-demo-") as tmp:
        dest = Path(tmp) / "repo"
        _run(["git", "clone", "--quiet", "--branch", "main", "--single-branch", "--", url, str(dest)])
        branches = _create_demo_branches(dest, base_ref="main", followup=followup or only_followup)
        if only_followup:
            _git(dest, "push", "--force", url, CLEAN_BRANCH)
            return {"repo": repo, "branches": {CLEAN_BRANCH: branches[CLEAN_BRANCH]}, "prs": {}}
        for branch in branches:
            _git(dest, "push", "--force", url, branch)
        _ensure_label(repo)
        prs = {}
        for branch, title, body in _pr_specs(followup):
            prs[branch] = _ensure_pr(repo, branch, title, body, reset=reset_prs)
        return {"repo": repo, "branches": branches, "prs": prs}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="setup_demo.py",
        description="Build or reset the three Seam demo pull requests.",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--local-only", action="store_true", help="Create a local git repository without pushing.")
    mode.add_argument("--push", action="store_true", help="Push demo branches to GitHub and open or update PRs.")
    parser.add_argument("--dest", type=Path, help="Destination directory for --local-only.")
    parser.add_argument("--repo", help="GitHub repository OWNER/NAME for --push.")
    parser.add_argument("--source-repo", type=Path, default=None, help="Local source repo for --local-only.")
    parser.add_argument("--followup", action="store_true", help="Include follow-up commit on demo/clean-ordinal.")
    parser.add_argument("--only-followup", action="store_true", help="Push only the follow-up commit on demo/clean-ordinal.")
    parser.add_argument("--reset-prs", action="store_true", help="Close existing open demo PRs before creating new ones.")
    args = parser.parse_args(argv)

    try:
        if args.local_only:
            if args.dest is None:
                parser.error("--local-only requires --dest")
            build_local_repo(args.dest, source_repo=args.source_repo, followup=args.followup)
            print(f"created local demo repository at {args.dest}")
            return 0
        if not args.repo:
            parser.error("--push requires --repo OWNER/NAME")
        push_demo(
            args.repo,
            followup=args.followup,
            reset_prs=args.reset_prs,
            only_followup=args.only_followup,
        )
        print(f"pushed demo branches to {args.repo}")
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

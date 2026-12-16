"""Detached git worktrees for the base and head commits, removed on exit."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


class GitError(RuntimeError):
    pass


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def resolve(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()


@contextmanager
def worktrees(repo: Path, base_sha: str, head_sha: str) -> Iterator[tuple[Path, Path]]:
    tmp = Path(tempfile.mkdtemp(prefix="seam-wt-"))
    try:
        for name, sha in (("base", base_sha), ("head", head_sha)):
            git(repo, "worktree", "add", "--detach", "--force", str(tmp / name), sha)
        yield tmp / "base", tmp / "head"
    finally:
        for name in ("base", "head"):
            if (tmp / name).exists():
                try:
                    git(repo, "worktree", "remove", "--force", str(tmp / name))
                except GitError:
                    pass
        handler = {"onexc" if sys.version_info >= (3, 12) else "onerror": _clear_readonly}
        shutil.rmtree(tmp, **handler)
        try:
            git(repo, "worktree", "prune")
        except GitError:
            pass


def _clear_readonly(func, path, _exc) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass

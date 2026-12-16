"""Clone pinned corpus repos and build their per-repo venvs (CONTRACTS 12)."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from typing import Callable

from eval import proc, store

REPOS = store.EVAL_DIR / "repos.toml"
CLONE_TIMEOUT_S = 900
INSTALL_TIMEOUT_S = 1200
IMPORT_TIMEOUT_S = 120


def load_repos(path: Path | None = None) -> list[dict]:
    p = Path(path) if path is not None else REPOS
    with p.open("rb") as f:
        data = tomllib.load(f)
    return list(data.get("repo", []))


def _tail(text: str, limit: int = 2000) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[-limit:]


def _run(cmd: list[str], *, cwd: Path | None = None, timeout: float, env: dict | None = None) -> subprocess.CompletedProcess:
    return proc.run_command(cmd, cwd=cwd, env=env or proc.clean_env(), timeout_s=timeout)


def _run_checked(cmd: list[str], *, cwd: Path | None = None, timeout: float, env: dict | None = None, what: str) -> str:
    try:
        result = _run(cmd, cwd=cwd, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{what} timed out after {timeout:.0f}s") from exc
    except OSError as exc:
        raise RuntimeError(f"{what} could not start: {exc}") from exc
    if result.returncode != 0:
        detail = _tail(result.stdout)
        raise RuntimeError(f"{what} failed (rc={result.returncode}): {detail}")
    return result.stdout


def _on_rm_error(func, path, exc_info):
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        pass


def _rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onerror=_on_rm_error)


def _git(args: list[str], repo: Path, *, timeout: float = CLONE_TIMEOUT_S) -> str:
    return _run_checked(["git", *args], cwd=repo, timeout=timeout, what=f"git {' '.join(args[:2])}")


def clone_commit(url: str, commit: str, dest: Path) -> None:
    if dest.exists():
        _rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    _git(["init", "-q"], dest)
    # Upstream bytes on every OS: a global core.autocrlf would rewrite line endings and every diff.
    _git(["config", "core.autocrlf", "false"], dest)
    _git(["remote", "add", "origin", url], dest)
    try:
        _git(["fetch", "--depth", "1", "-q", "origin", commit], dest)
        fetched = "FETCH_HEAD"
    except RuntimeError:
        # Some local/older servers do not allow fetching an unadvertised SHA.
        _git(["fetch", "-q", "origin"], dest, timeout=CLONE_TIMEOUT_S * 2)
        fetched = commit
    _git(["checkout", "-q", "--detach", fetched], dest)
    try:
        _git(["fetch", "--tags", "--depth", "1", "-q", "origin"], dest)
    except RuntimeError:
        pass
    head = _git(["rev-parse", "HEAD"], dest, timeout=60).strip()
    if head != commit:
        raise RuntimeError(f"checked out {head}, expected {commit}")


def is_cloned(repo: Path, commit: str) -> bool:
    if not (repo / ".git").exists():
        return False
    try:
        result = _run(["git", "rev-parse", "HEAD"], cwd=repo, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout.strip() == commit


def is_clean(repo: Path) -> bool:
    try:
        result = _run(["git", "status", "--porcelain"], cwd=repo, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and not result.stdout.strip()


def restore_clone(repo: Path, log: Callable[[str], None] | None = None) -> None:
    if not (repo / ".git").exists():
        return
    for args in (["checkout", "--", "."], ["clean", "-fd"]):
        try:
            result = _run(["git", *args], cwd=repo, timeout=120)
            if result.returncode != 0 and log is not None:
                log(f"restore {repo.name}: git {' '.join(args)} rc={result.returncode}: {_tail(result.stdout, 500)}")
        except (OSError, subprocess.TimeoutExpired) as exc:
            if log is not None:
                log(f"restore {repo.name}: git {' '.join(args)} failed: {exc}")


def venv_imports(py: Path, package: str, repo: Path) -> bool:
    if not py.exists():
        return False
    env = proc.clean_env()
    code = "import importlib, sys; importlib.import_module(sys.argv[1])"
    try:
        result = _run([str(py), "-c", code, package], cwd=repo, timeout=IMPORT_TIMEOUT_S, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _uv() -> str:
    return shutil.which("uv") or "uv"


def ensure_venv(name: str, spec: dict, repo: Path, log: Callable[[str], None]) -> Path:
    work = repo.parent
    work.mkdir(parents=True, exist_ok=True)
    py = store.venv_python(name)
    venv_dir = py.parent.parent
    if not py.exists():
        if venv_dir.exists():
            _rmtree(venv_dir)
        _run_checked(
            [_uv(), "venv", str(venv_dir), "--python", sys.executable],
            timeout=INSTALL_TIMEOUT_S,
            what=f"uv venv for {name}",
        )
    install = list(spec.get("install", []))
    if install:
        log(f"clone {name}: installing {' '.join(install)}")
        _run_checked(
            [_uv(), "pip", "install", "--python", str(py), *install],
            cwd=repo,
            timeout=INSTALL_TIMEOUT_S,
            what=f"uv pip install for {name}",
        )
    if not py.exists():
        raise RuntimeError(f"venv interpreter missing at {py}")
    return py


def run(
    *,
    force: bool = False,
    limit: int | None = None,
    log: Callable[[str], None] = print,
    repos_path: Path | None = None,
) -> dict:
    specs = load_repos(repos_path)
    if limit is not None:
        specs = specs[:limit]
    results: dict[str, dict] = {}
    counts = {"total": len(specs), "ok": 0, "failed": 0, "skipped": 0, "repos": results}

    for spec in specs:
        name = spec["name"]
        url = spec["url"]
        commit = spec["commit"]
        package = spec["package"]
        repo = store.repo_dir(name)
        py = store.venv_python(name)
        t0 = time.monotonic()
        try:
            cloned_now = False
            if not force and is_cloned(repo, commit) and venv_imports(py, package, repo):
                if not is_clean(repo):
                    log(f"clone {name}: restoring dirty clone at pinned commit")
                    restore_clone(repo, log)
                status = {
                    "status": "ok",
                    "skipped": True,
                    "clone_s": 0.0,
                    "install_s": 0.0,
                }
                results[name] = status
                counts["ok"] += 1
                counts["skipped"] += 1
                log(f"clone {name}: skipped (commit {commit[:12]} already present, import {package} ok)")
                continue

            if force or not is_cloned(repo, commit):
                clone_t0 = time.monotonic()
                log(f"clone {name}: cloning {url} @ {commit[:12]}")
                clone_commit(url, commit, repo)
                clone_s = round(time.monotonic() - clone_t0, 3)
                cloned_now = True
            else:
                clone_s = 0.0

            if not cloned_now and not is_clean(repo):
                log(f"clone {name}: restoring dirty clone at pinned commit")
                restore_clone(repo, log)

            install_t0 = time.monotonic()
            if force or cloned_now or not venv_imports(py, package, repo):
                py = ensure_venv(name, spec, repo, log)
            install_s = round(time.monotonic() - install_t0, 3)

            if not venv_imports(py, package, repo):
                raise RuntimeError(f"venv python cannot import {package}")

            status = {
                "status": "ok",
                "skipped": False,
                "clone_s": clone_s,
                "install_s": install_s,
            }
            results[name] = status
            counts["ok"] += 1
            log(f"clone {name}: ok (clone {clone_s:.1f}s, install {install_s:.1f}s, total {time.monotonic() - t0:.1f}s)")
        except Exception as exc:
            reason = str(exc)
            results[name] = {
                "status": "failed",
                "reason": reason,
                "clone_s": 0.0,
                "install_s": 0.0,
            }
            counts["failed"] += 1
            log(f"clone {name}: failed: {reason}")
    return counts

"""Shared subprocess, environment and node-id helpers for eval stages."""
from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path

SECRET_ENV = ("FIREWORKS_API_KEY",)


def clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    if extra:
        env.update(extra)
    for key in SECRET_ENV:
        env.pop(key, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def normalize_nodeid(nodeid: str) -> str:
    text = str(nodeid)
    if "::" in text:
        path, rest = text.split("::", 1)
        return path.replace("\\", "/") + "::" + rest
    return text.replace("\\", "/")


def kill_process_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                env=clean_env(),
            )
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            proc.kill()
        except OSError:
            pass
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass


def run_command(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout_s: float | None = None,
) -> subprocess.CompletedProcess:
    if env is None:
        env = clean_env()
    kwargs: dict = {
        "cwd": str(cwd) if cwd is not None else None,
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **kwargs)
    try:
        out, _ = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        kill_process_tree(proc)
        try:
            out, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            out = ""
        if not out and exc.output:
            out = exc.output if isinstance(exc.output, str) else exc.output.decode("utf-8", "replace")
        raise subprocess.TimeoutExpired(cmd, timeout_s or 0, output=out) from exc
    return subprocess.CompletedProcess(cmd, proc.returncode, out, None)


def _repo_pytest_config(repo_dir: Path) -> Path | None:
    candidates = (
        ("pytest.ini", "[pytest]"),
        (".pytest.ini", "[pytest]"),
        ("pyproject.toml", "[tool.pytest.ini_options]"),
        ("tox.ini", "[pytest]"),
        ("setup.cfg", "[tool:pytest]"),
    )
    for name, marker in candidates:
        path = repo_dir / name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if marker in text:
            return path
    return None


def pytest_collection_args(repo_dir: Path) -> list[str]:
    config = _repo_pytest_config(repo_dir)
    if config is None:
        work = repo_dir.parent
        work.mkdir(parents=True, exist_ok=True)
        config = work / "pytest-empty.ini"
        if not config.exists():
            config.write_text("[pytest]\n", encoding="utf-8", newline="\n")
    return [
        "-p",
        "no:cacheprovider",
        "-o",
        "addopts=",
        f"--rootdir={repo_dir}",
        "-c",
        str(config),
    ]

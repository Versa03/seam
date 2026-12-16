"""Orphaned workers: even a hard-killed CLI must take every worker process with it.

The worst case is a parent that dies without any cleanup, so only the workers' own
watchdog can stop them. The hard-kill tests run a repo whose changed function spins
forever with a long timeout, wait until a worker is busy inside that call, and then
kill the CLI tree root; an idle worker would exit on stdin EOF and hide a missing
watchdog, a spinning one cannot.

Each run of the CLI gets a unique env tag that workers inherit; the tests find worker
processes by that tag, so unrelated processes and workers from other test runs are
never touched.

On Windows the venv python.exe is a launcher that spawns the real interpreter as a
child, so the CLI and each worker can show up as two processes (launcher plus
interpreter). The tag filter matches any process whose command line runs worker.py,
which catches both, and the tests kill only the CLI tree ROOT.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import psutil
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tools.make_toy_repo import make  # noqa: E402

TAG_KEY = "SEAM_ORPHAN_TAG"
MAX_EXAMPLES = 50000
WORKER_APPEAR_S = 30.0
GONE_WITHIN_S = 5.0
NORMAL_GONE_WITHIN_S = 1.0

SPIN_BASE = {
    "pkg/__init__.py": "",
    "pkg/spin.py": '''def spin(x: int) -> int:
    return x
''',
    "seam.toml": '''timeout_s = 60.0
max_examples = 1

[strategies."pkg/spin.py::spin"]
x = "st.integers()"
''',
}

SPIN_HEAD = {
    "pkg/spin.py": '''def spin(x: int) -> int:
    while True:
        pass
''',
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=toy", "-c", "user.email=toy@example.invalid", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    )


def _make_spin_repo(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    _git(dest, "init", "-q", "-b", "main")
    for files, message in ((SPIN_BASE, "base"), (SPIN_HEAD, "refactor: spin")):
        for rel, text in files.items():
            path = dest / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        _git(dest, "add", "-A")
        _git(dest, "commit", "-q", "-m", message)
    return dest


@pytest.fixture(scope="module")
def toy(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make(tmp_path_factory.mktemp("orphans") / "repo")


@pytest.fixture(scope="module")
def spin_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _make_spin_repo(tmp_path_factory.mktemp("orphans") / "spin-repo")


def _tag() -> str:
    return uuid.uuid4().hex


def _start_cli(toy: Path, out: Path, tag: str, max_examples: int | None) -> subprocess.Popen:
    env = {**os.environ, "PYTHONPATH": str(ROOT), TAG_KEY: tag}
    cmd = [sys.executable, "-m", "seam_diff.cli", "check", "--repo", str(toy), "--out", str(out), "--quiet"]
    if max_examples is not None:
        cmd += ["--max-examples", str(max_examples)]
    return subprocess.Popen(
        cmd,
        cwd=str(toy),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )


def _tagged_workers(tag: str) -> list[psutil.Process]:
    found: list[psutil.Process] = []
    for proc in psutil.process_iter(["cmdline"]):
        cmd = proc.info.get("cmdline") or []
        if not any(str(part).endswith("worker.py") for part in cmd):
            continue
        try:
            if proc.environ().get(TAG_KEY) == tag:
                found.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return found


def _pids(procs: list[psutil.Process]) -> list[int]:
    return sorted(p.pid for p in procs)


def _cpu_total(proc: psutil.Process) -> float:
    times = proc.cpu_times()
    return float(times.user) + float(times.system)


def _wait_for_busy_worker(proc: subprocess.Popen, tag: str) -> list[psutil.Process]:
    """Wait until a tagged worker is burning CPU inside the spinning call."""
    deadline = time.monotonic() + WORKER_APPEAR_S
    while time.monotonic() < deadline:
        workers = _tagged_workers(tag)
        if workers:
            before: dict[int, float] = {}
            for worker in workers:
                try:
                    before[worker.pid] = _cpu_total(worker)
                except psutil.Error:
                    pass
            time.sleep(0.5)
            busy: list[psutil.Process] = []
            for worker in _tagged_workers(tag):
                try:
                    now = _cpu_total(worker)
                except psutil.Error:
                    continue
                if now - before.get(worker.pid, now) >= 0.25:
                    busy.append(worker)
            if busy:
                return busy
        if proc.poll() is not None:
            out = proc.stdout.read().decode("utf-8", "replace") if proc.stdout else ""
            err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
            pytest.fail(f"CLI exited with code {proc.returncode} before a worker was busy\n{out}\n{err}")
        time.sleep(0.1)
    pytest.fail(f"no tagged worker became busy within {WORKER_APPEAR_S} s")
    raise AssertionError("unreachable")


def _wait_gone(tag: str, timeout: float = GONE_WITHIN_S) -> list[psutil.Process]:
    """Poll until no tagged worker is left; return whatever is still alive at the deadline."""
    deadline = time.monotonic() + timeout
    survivors = _tagged_workers(tag)
    while survivors and time.monotonic() < deadline:
        time.sleep(0.1)
        survivors = _tagged_workers(tag)
    return survivors


def _cleanup(proc: subprocess.Popen, tag: str) -> None:
    if proc.poll() is None:
        try:
            proc.kill()
            proc.wait(timeout=5.0)
        except Exception:
            pass
    for worker in _tagged_workers(tag):
        try:
            worker.kill()
        except psutil.Error:
            pass


def test_hard_killed_root_leaves_no_workers(spin_repo: Path, tmp_path: Path):
    tag = _tag()
    proc = _start_cli(spin_repo, tmp_path, tag, None)
    try:
        busy = _wait_for_busy_worker(proc, tag)
        saw = _pids(_tagged_workers(tag))
        assert busy
        killed_at = time.monotonic()
        psutil.Process(proc.pid).kill()
        proc.wait(timeout=10.0)
        survivors = _wait_gone(tag)
        elapsed = time.monotonic() - killed_at
        assert not survivors, (
            f"{len(survivors)} tagged worker processes still alive {elapsed:.1f} s after the tree root was "
            f"hard-killed while a worker was spinning; pids at kill time {saw}, survivors {_pids(survivors)}"
        )
        print(f"HARD KILL: {len(saw)} tagged worker processes gone in {elapsed:.2f} s")
    finally:
        _cleanup(proc, tag)


def test_terminated_root_leaves_no_workers(spin_repo: Path, tmp_path: Path):
    tag = _tag()
    proc = _start_cli(spin_repo, tmp_path, tag, None)
    try:
        busy = _wait_for_busy_worker(proc, tag)
        saw = _pids(_tagged_workers(tag))
        assert busy
        stopped_at = time.monotonic()
        proc.terminate()
        proc.wait(timeout=10.0)
        survivors = _wait_gone(tag)
        elapsed = time.monotonic() - stopped_at
        assert not survivors, (
            f"{len(survivors)} tagged worker processes still alive {elapsed:.1f} s after the tree root was "
            f"terminated while a worker was spinning; pids at stop time {saw}, survivors {_pids(survivors)}"
        )
        print(f"TERMINATE: {len(saw)} tagged worker processes gone in {elapsed:.2f} s")
    finally:
        _cleanup(proc, tag)


def test_normal_run_leaves_no_workers(toy: Path, tmp_path: Path):
    tag = _tag()
    proc = _start_cli(toy, tmp_path, tag, None)
    try:
        proc.wait(timeout=60.0)
        assert proc.returncode in (0, 1), (
            f"normal run exited with code {proc.returncode}\n"
            f"{proc.stdout.read().decode('utf-8', 'replace') if proc.stdout else ''}\n"
            f"{proc.stderr.read().decode('utf-8', 'replace') if proc.stderr else ''}"
        )
        survivors = _wait_gone(tag, NORMAL_GONE_WITHIN_S)
        assert not survivors, (
            f"normal run left {len(survivors)} tagged worker processes behind: {_pids(survivors)}"
        )
        print("NORMAL RUN: no tagged worker processes left behind")
    finally:
        _cleanup(proc, tag)

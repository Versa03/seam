import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from seam_diff.cli import needs_hash_seed_reexec

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("value", [None, "1", "random"])
def test_needs_hash_seed_reexec_true(value):
    env = {} if value is None else {"PYTHONHASHSEED": value}
    assert needs_hash_seed_reexec(env) is True


def test_needs_hash_seed_reexec_false():
    assert needs_hash_seed_reexec({"PYTHONHASHSEED": "0"}) is False


def _run(args, seed):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONHASHSEED": seed}
    return subprocess.run(
        [sys.executable, *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


def test_cli_help_reexecs_with_seed():
    proc = _run(["-m", "seam_diff.cli", "--help"], "1")
    assert proc.returncode == 0, proc.stderr
    assert "usage: seam" in proc.stdout


def test_pinned_set_iteration_matches_across_processes():
    code = "print(''.join({'ab', 'cd', 'ef', 'gh'}))"
    first = _run(["-c", code], "0")
    second = _run(["-c", code], "0")
    assert first.returncode == 0 and second.returncode == 0
    assert first.stdout == second.stdout


def test_reexec_watchdog_exits_when_parent_dies():
    """A process that armed the parent watchdog exits once the watched pid dies."""
    parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    snippet = (
        "import os, sys, time\n"
        "from seam_diff.worker import _start_watchdog\n"
        f"_start_watchdog({parent.pid})\n"
        "time.sleep(60)\n"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    child = subprocess.Popen(
        [sys.executable, "-c", snippet],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(1.0)
        parent.kill()
        parent.wait(timeout=10)
        child.wait(timeout=15)
        assert child.returncode == 3
    finally:
        for proc in (parent, child):
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from seam_diff.cli import needs_hash_seed_reexec

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SLUGIFY = "textkit/slug.py::slugify"
INITIALS = "textkit/slug.py::initials"
SAVE_WORDS = "textkit/io.py::save_words"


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


def _seam(repo, *args):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONHASHSEED": "0"}
    return subprocess.run(
        [sys.executable, "-m", "seam_diff.cli", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )


def _repro(repo, receipt, fn):
    return _seam(repo, "repro", "--receipt", str(receipt), "--fn", fn, "--repo", str(repo))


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


# ---------------------------------------------------------------- seam repro e2e


@pytest.fixture(scope="module")
def toy(tmp_path_factory):
    """Toy repo with a real slugify divergence plus a clean receipt.json."""
    from tools.make_toy_repo import make

    repo = make(tmp_path_factory.mktemp("cli-toy") / "repo")
    out = tmp_path_factory.mktemp("cli-toy-out")
    proc = _seam(repo, "check", "--repo", str(repo), "--out", str(out), "--quiet")
    assert proc.returncode == 1, proc.stderr
    return repo, out


def _load_receipt(out):
    return json.loads((out / "receipt.json").read_text(encoding="utf-8"))


def _write_receipt(tmp_path, data, name="receipt.json"):
    path = tmp_path / name
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _entry(data, fn):
    return next(r for r in data["results"] if r["id"] == fn)


def test_repro_replays_divergence_from_fresh_clone(toy, tmp_path):
    repo, out = toy
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(repo), str(clone)], check=True, capture_output=True)
    proc = _repro(clone, out / "receipt.json", SLUGIFY)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "divergence reproduces" in proc.stdout
    assert "input:" in proc.stdout and "old:" in proc.stdout and "new:" in proc.stdout


def test_repro_does_not_reproduce_when_refs_identical(toy, tmp_path):
    repo, out = toy
    data = _load_receipt(out)
    data["base_sha"] = data["head_sha"]
    receipt = _write_receipt(tmp_path, data)
    proc = _repro(repo, receipt, SLUGIFY)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "divergence did not reproduce" in proc.stdout


def test_repro_reports_recorded_call_when_args_not_encoded(toy, tmp_path):
    repo, out = toy
    data = _load_receipt(out)
    div = _entry(data, SLUGIFY)["divergence"]
    assert div["args_encoded"] is not None
    recorded_old = div["old"]
    recorded_new = div["new"]
    div["args_encoded"] = None
    receipt = _write_receipt(tmp_path, data)
    proc = _repro(repo, receipt, SLUGIFY)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "input:" in proc.stdout
    assert "old:" in proc.stdout and "new:" in proc.stdout
    for obs in (recorded_old, recorded_new):
        shown = obs.get("value_repr") or obs.get("exc_type") or obs.get("kind")
        assert shown in proc.stdout
    assert "non-replayable" in proc.stderr
    assert "Decimal" in proc.stderr


def test_repro_rejects_non_divergence_fn(toy):
    repo, out = toy
    proc = _repro(repo, out / "receipt.json", INITIALS)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "did not diverge" in proc.stderr
    assert "NO_DIVERGENCE_FOUND" in proc.stderr


def test_repro_rejects_unverifiable_fn(toy):
    repo, out = toy
    proc = _repro(repo, out / "receipt.json", SAVE_WORDS)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "did not diverge" in proc.stderr
    assert "UNVERIFIABLE" in proc.stderr


def test_repro_rejects_unknown_fn(toy, tmp_path):
    repo, out = toy
    proc = _repro(repo, out / "receipt.json", "textkit/slug.py::nope")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "no result for" in proc.stderr


def test_repro_rejects_missing_receipt(toy, tmp_path):
    repo, _ = toy
    proc = _repro(repo, tmp_path / "missing.json", SLUGIFY)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "cannot read receipt" in proc.stderr


@pytest.mark.parametrize("text", ["{not json", '{"schema": "other/v9", "results": []}'])
def test_repro_rejects_invalid_receipt(toy, tmp_path, text):
    repo, _ = toy
    receipt = tmp_path / "bad.json"
    receipt.write_text(text, encoding="utf-8")
    proc = _repro(repo, receipt, SLUGIFY)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "invalid receipt" in proc.stderr


def test_repro_rejects_corrupt_args_encoded(toy, tmp_path):
    repo, out = toy
    data = _load_receipt(out)
    _entry(data, SLUGIFY)["divergence"]["args_encoded"] = {"t": "bogus", "v": None}
    receipt = _write_receipt(tmp_path, data)
    proc = _repro(repo, receipt, SLUGIFY)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "cannot decode" in proc.stderr


# ---------------------------------------------------------------- watchdog


def test_reexec_watchdog_exits_when_parent_dies(tmp_path):
    """A process spawned by `parent` arms the watchdog on the parent's pid.

    On POSIX the watchdog checks ``os.getppid()``, so the watched process must
    really be a child of the watched parent: `parent` spawns `child` directly
    and reports the child pid on stdout. `child` records the watchdog's exit
    code to a file (os._exit is patched before _start_watchdog runs) so the
    test can assert code 3 on both Windows and Linux.
    """
    child_py = tmp_path / "watchdog_child.py"
    child_py.write_text(
        "import os\n"
        "import time\n"
        "real_exit = os._exit\n"
        "def recording_exit(code):\n"
        "    try:\n"
        "        target = os.environ['SEAM_EXIT_FILE']\n"
        "        tmp = target + '.tmp'\n"
        "        with open(tmp, 'w') as fh:\n"
        "            fh.write(str(code))\n"
        "        os.replace(tmp, target)\n"
        "    finally:\n"
        "        real_exit(code)\n"
        "os._exit = recording_exit\n"
        "from seam_diff.worker import _start_watchdog\n"
        "_start_watchdog(int(os.environ['SEAM_PARENT_PID']))\n"
        "with open(os.environ['SEAM_READY_FILE'], 'w') as fh:\n"
        "    fh.write('ready')\n"
        "time.sleep(300)\n",
        encoding="utf-8",
    )
    parent_py = tmp_path / "watchdog_parent.py"
    parent_py.write_text(
        "import os\n"
        "import subprocess\n"
        "import sys\n"
        "import time\n"
        "child_py, root, exit_file, ready_file = sys.argv[1:5]\n"
        "env = dict(os.environ)\n"
        "env['PYTHONPATH'] = root\n"
        "env['SEAM_PARENT_PID'] = str(os.getpid())\n"
        "env['SEAM_EXIT_FILE'] = exit_file\n"
        "env['SEAM_READY_FILE'] = ready_file\n"
        "child = subprocess.Popen([sys.executable, child_py], env=env, stdin=subprocess.DEVNULL)\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(300)\n",
        encoding="utf-8",
    )
    exit_file = tmp_path / "child_exit.txt"
    ready_file = tmp_path / "child_ready.txt"
    parent = subprocess.Popen(
        [
            sys.executable,
            str(parent_py),
            str(child_py),
            str(ROOT),
            str(exit_file),
            str(ready_file),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    child_pid = None
    try:
        line = parent.stdout.readline().strip()
        child_pid = int(line)
        deadline = time.monotonic() + 30
        while not ready_file.exists():
            assert time.monotonic() < deadline, "child never armed the watchdog"
            assert parent.poll() is None, "parent exited before spawning child"
            time.sleep(0.05)
        parent.kill()
        parent.wait(timeout=10)
        deadline = time.monotonic() + 30
        while not exit_file.exists():
            assert time.monotonic() < deadline, "child did not exit after parent death"
            time.sleep(0.1)
        assert exit_file.read_text(encoding="utf-8").strip() == "3"
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=10)
        if child_pid is not None:
            try:
                os.kill(child_pid, 9)
            except OSError:
                pass
        for stream in (parent.stdout, parent.stderr):
            if stream is not None:
                stream.close()

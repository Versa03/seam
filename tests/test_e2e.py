"""End to end through the real CLI on the toy repo: verdicts, exit codes, determinism, repro, no orphans."""
import json
import os
import subprocess
import uuid
import sys
import time
from pathlib import Path

import psutil
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tools.make_toy_repo import make  # noqa: E402

VOLATILE = {"started_at", "elapsed_s"}
# Workers inherit this tag, so the orphan check ignores workers from other test runs on the machine.
RUN_TAG = uuid.uuid4().hex


def _seam(*args, cwd):
    return subprocess.run([sys.executable, "-m", "seam_diff.cli", *args], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", env={**os.environ, "PYTHONPATH": str(ROOT), "SEAM_E2E_TAG": RUN_TAG})


def _strip(obj):
    if isinstance(obj, dict):
        return {k: _strip(v) for k, v in obj.items() if k not in VOLATILE}
    if isinstance(obj, list):
        return [_strip(v) for v in obj]
    return obj


def _worker_pids():
    pids = set()
    for proc in psutil.process_iter(["cmdline"]):
        cmd = proc.info.get("cmdline") or []
        if not any(part.endswith("worker.py") for part in cmd):
            continue
        try:
            if proc.environ().get("SEAM_E2E_TAG") == RUN_TAG:
                pids.add(proc.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return pids


@pytest.fixture(scope="module")
def toy(tmp_path_factory):
    return make(tmp_path_factory.mktemp("toy") / "repo")


@pytest.fixture(scope="module")
def first_run(toy, tmp_path_factory):
    out = tmp_path_factory.mktemp("out1")
    before = _worker_pids()
    t0 = time.monotonic()
    proc = _seam("check", "--repo", str(toy), "--out", str(out), "--quiet", cwd=toy)
    return proc, out, time.monotonic() - t0, before


def test_slugify_divergence_under_10s(first_run):
    proc, out, seconds, _ = first_run
    assert proc.returncode == 1, proc.stderr
    assert "textkit/slug.py::slugify" in proc.stdout
    assert "DIVERGENCE" in proc.stdout
    assert seconds < 10, f"took {seconds:.1f} s"
    data = json.loads((out / "receipt.json").read_text(encoding="utf-8"))
    by_id = {r["id"]: r for r in data["results"]}
    slug = by_id["textkit/slug.py::slugify"]
    assert slug["verdict"] == "DIVERGENCE"
    assert slug["divergence"]["shrunk"] is True
    assert by_id["textkit/slug.py::initials"]["verdict"] == "NO_DIVERGENCE_FOUND"
    assert by_id["textkit/io.py::save_words"]["reason"] == "io_static"


def test_same_seed_gives_identical_receipt(first_run, toy, tmp_path):
    _, out1, _, _ = first_run
    proc = _seam("check", "--repo", str(toy), "--out", str(tmp_path), "--quiet", cwd=toy)
    assert proc.returncode == 1, proc.stderr
    a = json.loads((out1 / "receipt.json").read_text(encoding="utf-8"))
    b = json.loads((tmp_path / "receipt.json").read_text(encoding="utf-8"))
    assert json.dumps(_strip(a), sort_keys=True) == json.dumps(_strip(b), sort_keys=True)


def test_repro_replays_divergence(first_run, toy):
    _, out, _, _ = first_run
    proc = _seam("repro", "--receipt", str(out / "receipt.json"), "--fn", "textkit/slug.py::slugify",
               "--repo", str(toy), cwd=toy)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "divergence reproduces" in proc.stdout


def test_bad_ref_is_tool_error(toy):
    proc = _seam("check", "--repo", str(toy), "--base", "no-such-ref", "--quiet", "--out", str(toy / "out"), cwd=toy)
    assert proc.returncode == 2


def test_no_orphan_workers(first_run):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _worker_pids():
        time.sleep(0.2)
    assert not _worker_pids()


def test_rendered_output_has_no_banned_words(first_run):
    from tests.test_wording import offending_lines

    proc, out, _, _ = first_run
    for text in (proc.stdout, (out / "receipt.md").read_text(encoding="utf-8"),
                 (out / "receipt.json").read_text(encoding="utf-8")):
        assert offending_lines(text) == []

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

# Timestamps, wall-clock elapsed_s, and CPU microsecond timing fields vary across runs.
# Peak memory bytes (tracemalloc), mem_ratio, mem_regression, scaling sizes/mem_growth,
# and all behavioral fields MUST stay byte-identical across repeated same-seed runs.
VOLATILE = {
    "started_at",
    "elapsed_s",
    "old_cpu_median_us",
    "new_cpu_median_us",
    "cpu_ratio",
    "old_cpu_iqr_us",
    "new_cpu_iqr_us",
    "old_cpu_us",
    "new_cpu_us",
    "old_cpu_growth",
    "new_cpu_growth",
}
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
    from seam_diff.receipt import receipt_from_dict, to_markdown, validate_receipt_json

    _, out1, _, _ = first_run
    proc = _seam("check", "--repo", str(toy), "--out", str(tmp_path), "--quiet", cwd=toy)
    assert proc.returncode == 1, proc.stderr
    text1 = (out1 / "receipt.json").read_text(encoding="utf-8")
    text2 = (tmp_path / "receipt.json").read_text(encoding="utf-8")
    a = validate_receipt_json(text1)
    b = validate_receipt_json(text2)
    assert to_markdown(receipt_from_dict(a)) == (out1 / "receipt.md").read_text(encoding="utf-8")
    res_a = next(r for r in a["results"] if r["id"] == "textkit/slug.py::initials")["resources"]
    res_b = next(r for r in b["results"] if r["id"] == "textkit/slug.py::initials")["resources"]
    assert res_a is not None and res_b is not None
    assert res_a["old_peak_mem_bytes"] == res_b["old_peak_mem_bytes"]
    assert res_a["new_peak_mem_bytes"] == res_b["new_peak_mem_bytes"]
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


def test_resource_regression_e2e_mem_and_scaling_and_gate(tmp_path):
    from seam_diff.receipt import receipt_from_dict, to_markdown, validate_receipt_json
    from tests.test_wording import offending_lines

    repo = tmp_path / "perf_repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(
            ["git", "-c", "user.name=seam", "-c", "user.email=seam@example.invalid", *args],
            cwd=repo,
            check=True,
            capture_output=True,
        )

    git("init", "-q", "-b", "main")
    (repo / "perfkit.py").write_text(
        "def sum_squares(xs: list[int]) -> int:\n"
        "    return sum(x * x for x in xs)\n\n"
        "def count_matching_pairs(nums: list[int]) -> int:\n"
        "    counts: dict[int, int] = {}\n"
        "    for x in nums:\n"
        "        counts[x] = counts.get(x, 0) + 1\n"
        "    return sum(c * (c - 1) // 2 for c in counts.values())\n\n"
        "def running_totals(values: list[int]) -> list[int]:\n"
        "    out: list[int] = []\n"
        "    acc = 0\n"
        "    for v in values:\n"
        "        acc += v\n"
        "        out.append(acc)\n"
        "    return out\n",
        encoding="utf-8",
        newline="\n",
    )
    git("add", "-A")
    git("commit", "-q", "-m", "base")

    (repo / "perfkit.py").write_text(
        "import itertools\n\n"
        "def sum_squares(xs: list[int]) -> int:\n"
        "    buf = [x * x for x in xs] * 25\n"
        "    return sum(buf[:len(xs)])\n\n"
        "def count_matching_pairs(nums: list[int]) -> int:\n"
        "    total = 0\n"
        "    n = len(nums)\n"
        "    for i in range(n):\n"
        "        for j in range(i + 1, n):\n"
        "            if nums[i] == nums[j]:\n"
        "                total += 1\n"
        "    return total\n\n"
        "def running_totals(values: list[int]) -> list[int]:\n"
        "    return list(itertools.accumulate(values))\n",
        encoding="utf-8",
        newline="\n",
    )
    git("add", "-A")
    git("commit", "-q", "-m", "refactor")

    out1 = tmp_path / "out1"
    out2 = tmp_path / "out2"
    p1 = _seam("check", "--repo", str(repo), "--out", str(out1), "--seed", "1729", "--quiet", cwd=repo)
    p2 = _seam("check", "--repo", str(repo), "--out", str(out2), "--seed", "1729", "--quiet", cwd=repo)
    assert p1.returncode == 0, p1.stdout + p1.stderr
    assert p2.returncode == 0, p2.stdout + p2.stderr

    text1 = (out1 / "receipt.json").read_text(encoding="utf-8")
    text2 = (out2 / "receipt.json").read_text(encoding="utf-8")
    md1 = (out1 / "receipt.md").read_text(encoding="utf-8")
    d1 = validate_receipt_json(text1)
    d2 = validate_receipt_json(text2)
    assert to_markdown(receipt_from_dict(d1)) == md1
    assert offending_lines(md1) == []
    assert offending_lines(text1) == []
    assert offending_lines(p1.stdout) == []
    assert "Resource regression" in md1

    by_id1 = {r["id"]: r for r in d1["results"]}
    by_id2 = {r["id"]: r for r in d2["results"]}

    for fn in ("perfkit.py::sum_squares", "perfkit.py::count_matching_pairs", "perfkit.py::running_totals"):
        assert by_id1[fn]["verdict"] == "NO_DIVERGENCE_FOUND"
        assert by_id1[fn]["resources"]["old_peak_mem_bytes"] == by_id2[fn]["resources"]["old_peak_mem_bytes"]
        assert by_id1[fn]["resources"]["new_peak_mem_bytes"] == by_id2[fn]["resources"]["new_peak_mem_bytes"]

    mem_res = by_id1["perfkit.py::sum_squares"]["resources"]
    assert mem_res["mem_regression"] is True
    assert mem_res["new_peak_mem_bytes"] - mem_res["old_peak_mem_bytes"] >= 65536
    assert mem_res["mem_ratio"] >= 3.0

    scale_res = by_id1["perfkit.py::count_matching_pairs"]["resources"]
    assert scale_res["cpu_regression"] is True
    assert scale_res["scaling"] is not None
    assert scale_res["scaling"]["scaling_regression"] is True
    assert scale_res["scaling"]["new_cpu_growth"] >= scale_res["scaling"]["old_cpu_growth"] * 2.5

    clean_res = by_id1["perfkit.py::running_totals"]["resources"]
    assert clean_res["mem_regression"] is False
    assert clean_res["cpu_regression"] is False
    assert clean_res["scaling"] is None or clean_res["scaling"]["scaling_regression"] is False

    assert json.dumps(_strip(d1), sort_keys=True) == json.dumps(_strip(d2), sort_keys=True)

    (repo / "seam.toml").write_text("fail_on_resource_regression = true\n", encoding="utf-8")
    out3 = tmp_path / "out3"
    p3 = _seam("check", "--repo", str(repo), "--out", str(out3), "--seed", "1729", "--quiet", cwd=repo)
    assert p3.returncode == 1, p3.stdout + p3.stderr

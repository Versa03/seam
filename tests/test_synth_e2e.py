"""End to end through run_check: synthesized strategies, cache hits, no-key detail, no orphan workers."""
from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import psutil

from seam_diff.check import run_check
from seam_diff.llm import FakeClient
from seam_diff.model import Config, Reason, Verdict
from seam_diff.receipt import to_json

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
TAG_KEY = "SEAM_SYNTH_E2E_TAG"
REPLY = '{"x": "st.integers(min_value=-1000, max_value=1000)"}'

BASE = {
    "pkg/__init__.py": "",
    "pkg/mods.py": '''def double(x):
    return x * 2


def same(x):
    return x + 1
''',
}

HEAD = {
    "pkg/mods.py": '''def double(x):
    return x * 3


def same(x):
    return 1 + x
''',
}


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=toy", "-c", "user.email=toy@example.invalid", "-C", str(repo), *args],
        check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return proc.stdout.strip()


def _make_repo(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    _git(dest, "init", "-q", "-b", "main")
    for files, message in ((BASE, "base"), (HEAD, "refactor: mods")):
        for rel, text in files.items():
            path = dest / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        _git(dest, "add", "-A")
        _git(dest, "commit", "-q", "-m", message)
    return dest


def _strip(obj):
    if isinstance(obj, dict):
        return {k: _strip(v) for k, v in obj.items() if k not in VOLATILE}
    if isinstance(obj, list):
        return [_strip(v) for v in obj]
    return obj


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


def test_synthesis_check_cache_and_no_key_detail(tmp_path, monkeypatch):
    repo = _make_repo(tmp_path / "repo")
    base_sha = _git(repo, "rev-parse", "HEAD~1")
    head_sha = _git(repo, "rev-parse", "HEAD")
    tag = uuid.uuid4().hex
    monkeypatch.setenv(TAG_KEY, tag)
    cfg = Config(probe_examples=20)
    try:
        first = run_check(
            repo, base_sha, head_sha, seed=1729, cfg=cfg, client=FakeClient([REPLY, REPLY])
        )
        by_id = {r.pair.id: r for r in first.results}
        double = by_id["pkg/mods.py::double"]
        same = by_id["pkg/mods.py::same"]
        assert double.verdict == Verdict.DIVERGENCE
        assert same.verdict == Verdict.NO_DIVERGENCE_FOUND
        for result in (double, same):
            assert result.strategy is not None
            assert result.strategy.source == "model"
            assert result.strategy.model == "fake-model"
            assert result.strategy.rounds == 0
            assert result.strategy.cache_key is not None
        assert (repo / ".seam-cache" / "strategies").is_dir()
        assert len(list((repo / ".seam-cache" / "strategies").glob("*.json"))) == 2

        cached = run_check(
            repo, base_sha, head_sha, seed=1729, cfg=cfg, client=FakeClient([])
        )
        assert {r.pair.id: r.verdict for r in cached.results} == {
            "pkg/mods.py::double": Verdict.DIVERGENCE,
            "pkg/mods.py::same": Verdict.NO_DIVERGENCE_FOUND,
        }
        for result in cached.results:
            assert result.strategy is not None
            assert result.strategy.source == "model"
            assert result.strategy.cache_key is not None
        a = _strip(json.loads(to_json(first)))
        b = _strip(json.loads(to_json(cached)))
        assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)

        shutil.rmtree(repo / ".seam-cache")
        monkeypatch.delenv("FIREWORKS_API_KEY", raising=False)
        no_key = run_check(repo, base_sha, head_sha, seed=1729, cfg=cfg, client=None)
        for result in no_key.results:
            assert result.verdict == Verdict.UNVERIFIABLE
            assert result.reason == Reason.NO_STRATEGY
            assert result.detail == (
                "parameter 'x' has no annotation and no override; "
                "set FIREWORKS_API_KEY to synthesize a strategy"
            )

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and _tagged_workers(tag):
            time.sleep(0.1)
        assert _tagged_workers(tag) == []
    finally:
        for worker in _tagged_workers(tag):
            try:
                worker.kill()
            except psutil.Error:
                pass


def test_bad_user_override_fails_before_synthesis(tmp_path):
    repo = tmp_path / "override_repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    base_files = {"pkg/__init__.py": "", "pkg/mods.py": "def f(x, y):\n    return x + y\n"}
    head_files = {"pkg/mods.py": "def f(x, y):\n    return x + y * 2\n"}
    for files, message in ((base_files, "base"), (head_files, "head")):
        for rel, text in files.items():
            path = repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", message)
    base_sha = _git(repo, "rev-parse", "HEAD~1")
    head_sha = _git(repo, "rev-parse", "HEAD")
    cfg = Config(
        probe_examples=20,
        strategies={"pkg/mods.py::f": {"y": "os.system('ls')"}},
    )
    client = FakeClient([REPLY])
    receipt = run_check(repo, base_sha, head_sha, seed=1729, cfg=cfg, client=client)
    result = receipt.results[0]
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.NO_STRATEGY
    assert result.detail.startswith("override for 'y':")
    assert "not allowed" in result.detail
    assert client.calls == []
    assert not (repo / ".seam-cache").exists()

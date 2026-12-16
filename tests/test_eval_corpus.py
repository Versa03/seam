from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from eval import baseline, clone, proc, run_corpus, sample, store


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return proc.stdout


def _init_repo(repo: Path, files: dict[str, str]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="\n")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "base")
    return _git(repo, "rev-parse", "HEAD").strip()


def _write_repos_toml(path: Path, repo_name: str, url: str, commit: str, package: str = "demo", install: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    install_value = json.dumps(install or [])
    path.write_text(
        f'''[[repo]]
name = "{repo_name}"
url = "{url}"
commit = "{commit}"
license = "MIT"
package = "{package}"
src = "."
tests = "tests"
install = {install_value}
''',
        encoding="utf-8",
        newline="\n",
    )


def _patch_store(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setattr(store, "EVAL_DIR", root)
    monkeypatch.setattr(store, "WORK", root / ".work")
    monkeypatch.setattr(store, "MANIFEST", root / "manifest.jsonl")
    monkeypatch.setattr(store, "BASELINE", root / "results" / "baseline.jsonl")
    monkeypatch.setattr(store, "LOGS", root / "logs")


def test_clone_idempotent_local_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _patch_store(monkeypatch, tmp_path / "evalroot")
    upstream = tmp_path / "upstream"
    sha = _init_repo(
        upstream,
        {
            "demo/__init__.py": "def value():\n    return 1\n",
        },
    )
    toml_path = tmp_path / "evalroot" / "repos.toml"
    toml_path.parent.mkdir(parents=True, exist_ok=True)
    _write_repos_toml(toml_path, "demo", upstream.as_uri(), sha)
    monkeypatch.setattr(clone, "REPOS", toml_path)

    logs: list[str] = []
    first = clone.run(log=logs.append)
    assert first["ok"] == 1 and first["failed"] == 0 and first["skipped"] == 0
    repo_dir = store.repo_dir("demo")
    assert _git(repo_dir, "rev-parse", "HEAD").strip() == sha
    assert store.venv_python("demo").exists()

    second = clone.run(log=logs.append)
    assert second["ok"] == 1 and second["skipped"] == 1
    assert second["repos"]["demo"]["skipped"] is True
    assert second["repos"]["demo"]["clone_s"] == 0.0
    assert any("skipped" in line for line in logs)

    (repo_dir / "untracked.txt").write_text("dirty\n", encoding="utf-8")
    third = clone.run(log=logs.append)
    assert third["skipped"] == 1
    assert _git(repo_dir, "status", "--porcelain").strip() == ""
    assert not (repo_dir / "untracked.txt").exists()


def test_clone_keeps_upstream_line_endings_despite_global_autocrlf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text("[core]\n\tautocrlf = true\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    upstream = tmp_path / "upstream"
    sha = _init_repo(upstream, {"demo/__init__.py": "def f():\n    return 1\n"})
    dest = tmp_path / "clone"
    clone.clone_commit(upstream.as_uri(), sha, dest)
    assert (dest / "demo" / "__init__.py").read_bytes() == b"def f():\n    return 1\n"


def _add_function(lines: list[str], name: str, body_count: int, *, prefix: str = "def ", decorator: str | None = None) -> tuple[int, int]:
    if decorator:
        lines.append(decorator)
    start = len(lines) + 1
    lines.append(f"{prefix}{name}(x):")
    for i in range(body_count):
        if i == 0:
            lines.append("    y = x + 1")
        elif i == body_count - 1:
            lines.append("    return y")
        else:
            lines.append(f"    y += {i}")
    end = len(lines)
    return start, end


def test_sampling_rules_from_handwritten_coverage(tmp_path: Path):
    lines: list[str] = []
    spans: dict[str, tuple[int, int]] = {}
    spans["good"] = _add_function(lines, "good", 7)
    lines.append("")
    spans["too_short"] = _add_function(lines, "too_short", 5)
    lines.append("")
    spans["too_long"] = _add_function(lines, "too_long", 81)
    lines.append("")
    spans["async_fn"] = _add_function(lines, "async_fn", 7, prefix="async def ")
    lines.append("")
    spans["decorated"] = _add_function(lines, "decorated", 7, decorator="@dec")
    lines.append("")
    spans["uncovered"] = _add_function(lines, "uncovered", 7)
    lines.append("")
    spans["def_only"] = _add_function(lines, "def_only", 7)
    lines.append("")
    spans["many_tests"] = _add_function(lines, "many_tests", 7)
    lines.append("")
    class_start = len(lines) + 1
    lines.append("class C:")
    lines.append("    def meth(self, x):")
    for i in range(7):
        lines.append(f"        x += {i}")
    lines.append("    return x")
    spans["meth"] = (class_start + 1, len(lines))
    lines.append("")
    outer_start = len(lines) + 1
    lines.append("def outer(x):")
    inner_start = len(lines) + 1
    lines.append("    def inner(x):")
    for i in range(6):
        lines.append(f"        x += {i}")
    lines.append("        return x")
    lines.append("    return inner(x)")
    spans["outer"] = (outer_start, len(lines))
    spans["inner"] = (inner_start, len(lines) - 1)

    repo_dir = tmp_path / "repo"
    (repo_dir / "demo").mkdir(parents=True)
    (repo_dir / "tests").mkdir()
    (repo_dir / "docs").mkdir()
    (repo_dir / "vendor").mkdir()
    source = "\n".join(lines) + "\n"
    (repo_dir / "demo" / "mod.py").write_text(source, encoding="utf-8")
    (repo_dir / "demo" / "conftest.py").write_text(source, encoding="utf-8")
    (repo_dir / "tests" / "test_helper.py").write_text(source, encoding="utf-8")
    (repo_dir / "docs" / "conf.py").write_text(source, encoding="utf-8")
    (repo_dir / "vendor" / "lib.py").write_text(source, encoding="utf-8")

    def cover(start: int, end: int, contexts: list[str]) -> dict[str, list[str]]:
        return {str(line): list(contexts) for line in range(start + 1, end + 1)}

    good_ctx = [
        "tests/test_mod.py::test_good|run",
        "tests/test_mod.py::test_good|setup",
        "tests/test_mod.py::test_other|run",
        "tests\\test_mod.py::test_iter[\\u2028]|run",
    ]
    contexts: dict[str, list[str]] = {}
    contexts.update(cover(*spans["good"], good_ctx))
    for name in ("too_short", "too_long", "async_fn", "decorated", "many_tests", "meth", "outer", "inner"):
        contexts.update(cover(*spans[name], ["tests/test_mod.py::test_any|run"]))
    contexts[str(spans["def_only"][0])] = ["tests/test_mod.py::test_def_only|run"]
    contexts.update(cover(*spans["def_only"], []))
    many = [f"tests/test_mod.py::test_{i:02d}|run" for i in range(25)]
    contexts.update(cover(*spans["many_tests"], many))

    cov = {
        "files": {
            "demo/mod.py": {"executed_lines": list(range(1, len(lines) + 1)), "contexts": contexts},
            "demo/conftest.py": {"executed_lines": [1], "contexts": {str(spans["good"][0] + 1): ["tests/test_mod.py::test_any|run"]}},
            "tests/test_helper.py": {"executed_lines": [1], "contexts": {str(spans["good"][0] + 1): ["tests/test_mod.py::test_any|run"]}},
            "docs/conf.py": {"executed_lines": [1], "contexts": {str(spans["good"][0] + 1): ["tests/test_mod.py::test_any|run"]}},
            "vendor/lib.py": {"executed_lines": [1], "contexts": {str(spans["good"][0] + 1): ["tests/test_mod.py::test_any|run"]}},
        }
    }

    candidates = sample.candidate_functions("demo", "a" * 40, repo_dir, cov)
    by_name = {r["qualname"]: r for r in candidates}
    assert set(by_name) == {"good", "decorated", "outer", "many_tests"}
    assert "too_short" not in by_name and "too_long" not in by_name
    assert "async_fn" not in by_name and "meth" not in by_name and "inner" not in by_name
    assert "uncovered" not in by_name and "def_only" not in by_name

    good = by_name["good"]
    start, end = spans["good"]
    assert (good["start"], good["end"], good["lines"]) == (start, end, end - start + 1)
    assert 8 <= good["lines"] <= 80
    assert good["id"] == "demo::demo/mod.py::good"
    assert good["path"] == "demo/mod.py"
    assert good["tests"] == [
        "tests/test_mod.py::test_good",
        "tests/test_mod.py::test_iter[\\u2028]",
        "tests/test_mod.py::test_other",
    ]

    decorated = by_name["decorated"]
    assert decorated["start"] == spans["decorated"][0]
    assert decorated["lines"] == 8
    assert source.splitlines()[decorated["start"] - 2] == "@dec"

    many_tests = by_name["many_tests"]
    assert len(many_tests["tests"]) == 20
    assert many_tests["tests"] == sorted(many_tests["tests"])
    assert many_tests["tests"][0] == "tests/test_mod.py::test_00"


def test_selection_is_deterministic_and_capped():
    def make(repo: str, count: int) -> list[dict]:
        return [{"id": f"{repo}::{i:03d}", "repo": repo} for i in range(count)]

    cands = {"a": make("a", 40), "b": make("b", 40), "c": make("c", 40)}
    first = sample.select_functions(cands, target=30, per_repo_cap=20, seed=1729)
    second = sample.select_functions(cands, target=30, per_repo_cap=20, seed=1729)
    assert [r["id"] for r in first] == [r["id"] for r in second]
    assert len(first) == 30
    counts = {repo: sum(1 for r in first if r["repo"] == repo) for repo in cands}
    assert counts == {"a": 10, "b": 10, "c": 10}

    capped = sample.select_functions({"a": make("a", 50), "b": make("b", 50)}, target=120, per_repo_cap=20, seed=1729)
    assert len(capped) == 40
    assert sum(1 for r in capped if r["repo"] == "a") == 20
    assert sum(1 for r in capped if r["repo"] == "b") == 20


DEMO_INIT = """def add(a, b):
    return a + b


def sub(a, b):
    return a - b


def always_fail(x):
    return x * 2
"""

DEMO_TEST = """import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from demo import add, always_fail, sub


def test_add():
    assert add(2, 3) == 5


def test_sub():
    assert sub(5, 2) == 3


def test_always_fail():
    assert always_fail(2) == 5
"""


def _diff_for(upstream: Path, filename: str, new_content: str, extra: tuple[str, str] | None = None) -> str:
    path = upstream / filename
    path.write_text(new_content, encoding="utf-8", newline="\n")
    if extra is not None:
        extra_path = upstream / extra[0]
        extra_path.write_text(extra[1], encoding="utf-8", newline="\n")
        _git(upstream, "add", "-N", extra[0])
    diff = _git(upstream, "diff", "--", filename, *([extra[0]] if extra else []))
    _git(upstream, "checkout", "--", ".")
    if extra is not None:
        _git(upstream, "reset", "-q")
        extra_path.unlink(missing_ok=True)
    return diff


def test_baseline_status_logic_and_clean_clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "evalroot"
    _patch_store(monkeypatch, root)
    monkeypatch.setattr(store, "venv_python", lambda name: Path(sys.executable))

    upstream = tmp_path / "upstream"
    sha = _init_repo(upstream, {"demo/__init__.py": DEMO_INIT, "tests/test_demo.py": DEMO_TEST})

    refactors_dir = root / "refactors"
    refactors_dir.mkdir(parents=True)
    pass_diff = _diff_for(
        upstream,
        "demo/__init__.py",
        DEMO_INIT.replace("return a + b", "return b + a"),
        extra=("demo/extra.py", "X = 1\n"),
    )
    caught_diff = _diff_for(upstream, "demo/__init__.py", DEMO_INIT.replace("return a + b", "return a - b"))
    bad_diff = """diff --git a/demo/__init__.py b/demo/__init__.py
--- a/demo/__init__.py
+++ b/demo/__init__.py
@@ -1,2 +1,2 @@
 def missing():
-    return 1
+    return 2
"""
    (refactors_dir / "pass.diff").write_text(pass_diff, encoding="utf-8")
    (refactors_dir / "caught.diff").write_text(caught_diff, encoding="utf-8")
    (refactors_dir / "bad.diff").write_text(bad_diff, encoding="utf-8")

    repo_dir = store.repo_dir("demo")
    clone.clone_commit(upstream.as_uri(), sha, repo_dir)

    functions = [
        {"id": "demo::demo/__init__.py::add", "repo": "demo", "commit": sha, "path": "demo/__init__.py", "qualname": "add", "start": 1, "end": 2, "lines": 2, "tests": ["tests/test_demo.py::test_add"]},
        {"id": "demo::demo/__init__.py::sub", "repo": "demo", "commit": sha, "path": "demo/__init__.py", "qualname": "sub", "start": 5, "end": 6, "lines": 2, "tests": ["tests/test_demo.py::test_sub"]},
        {"id": "demo::demo/__init__.py::always_fail", "repo": "demo", "commit": sha, "path": "demo/__init__.py", "qualname": "always_fail", "start": 9, "end": 10, "lines": 2, "tests": ["tests/test_demo.py::test_always_fail"]},
    ]
    store.replace_kind("function", functions, path=store.MANIFEST)
    refactors = [
        {"id": "demo::demo/__init__.py::add#r1", "function": "demo::demo/__init__.py::add", "model": "m", "generator": "fireworks-router", "diff": "refactors/pass.diff", "imports": True},
        {"id": "demo::demo/__init__.py::add#r2", "function": "demo::demo/__init__.py::add", "model": "m", "generator": "fireworks-router", "diff": "refactors/caught.diff", "imports": True},
        {"id": "demo::demo/__init__.py::sub#r1", "function": "demo::demo/__init__.py::sub", "model": "m", "generator": "fireworks-router", "diff": "refactors/pass.diff", "imports": True},
        {"id": "demo::demo/__init__.py::sub#r2", "function": "demo::demo/__init__.py::sub", "model": "m", "generator": "fireworks-router", "diff": "refactors/bad.diff", "imports": True},
        {"id": "demo::demo/__init__.py::always_fail#r1", "function": "demo::demo/__init__.py::always_fail", "model": "m", "generator": "fireworks-router", "diff": "refactors/pass.diff", "imports": True},
    ]
    store.replace_kind("refactor", refactors, path=store.MANIFEST)
    mutants = [
        {"id": "demo::demo/__init__.py::add#r1#m1", "refactor": "demo::demo/__init__.py::add#r1", "operator": "boundary_flip", "diff": "refactors/caught.diff"},
    ]
    store.replace_kind("mutant", mutants, path=store.MANIFEST)

    logs: list[str] = []
    counts = baseline.run(log=logs.append)
    assert counts["processed"] == 6
    assert counts["pass"] == 2
    assert counts["caught"] == 2
    assert counts["base_fail"] == 1
    assert counts["apply_failed"] == 1
    assert counts["error"] == 0
    assert counts["results"]["demo::demo/__init__.py::add#r1"] == "pass"
    assert counts["results"]["demo::demo/__init__.py::add#r2"] == "caught"
    assert counts["results"]["demo::demo/__init__.py::sub#r2"] == "apply_failed"
    assert counts["results"]["demo::demo/__init__.py::always_fail#r1"] == "base_fail"
    assert counts["results"]["demo::demo/__init__.py::add#r1#m1"] == "caught"

    records = {r["id"]: r for r in store.read(store.BASELINE)}
    assert records["demo::demo/__init__.py::add#r2"]["failed"] == ["tests/test_demo.py::test_add"]
    assert records["demo::demo/__init__.py::add#r1"]["failed"] == []
    assert records["demo::demo/__init__.py::sub#r2"]["failed"] == []
    assert records["demo::demo/__init__.py::always_fail#r1"]["failed"] == []
    assert all(isinstance(r["elapsed_s"], (int, float)) for r in records.values())

    base_records = {r["id"]: r for r in store.read(root / "results" / "base_tests.jsonl")}
    assert set(base_records) == {
        "demo::demo/__init__.py::add",
        "demo::demo/__init__.py::sub",
        "demo::demo/__init__.py::always_fail",
    }
    assert base_records["demo::demo/__init__.py::always_fail"]["failed"] == ["tests/test_demo.py::test_always_fail"]

    assert _git(repo_dir, "status", "--porcelain").strip() == ""
    assert _git(repo_dir, "rev-parse", "HEAD").strip() == sha
    assert not (repo_dir / "demo" / "extra.py").exists()

    again = baseline.run(log=logs.append)
    assert again["processed"] == 0
    assert again["skipped"] == 6

    logs.clear()
    forced = baseline.run(force=True, log=logs.append)
    assert forced["processed"] == 6
    assert forced["pass"] == 2 and forced["caught"] == 2 and forced["base_fail"] == 1
    base_logs = [line for line in logs if ": base tests " in line]
    assert len(base_logs) == 3


def test_clean_env_drops_api_key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FIREWORKS_API_KEY", "secret-value")
    env = proc.clean_env({"COVERAGE_FILE": "x.data"})
    assert "FIREWORKS_API_KEY" not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GCM_INTERACTIVE"] == "never"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert env["COVERAGE_FILE"] == "x.data"


def test_normalize_nodeid_only_rewrites_path():
    assert proc.normalize_nodeid("tests\\test_mod.py::test_iter[\\u2028]") == "tests/test_mod.py::test_iter[\\u2028]"
    assert proc.normalize_nodeid("tests\\test_mod.py") == "tests/test_mod.py"


def test_run_command_kills_process_tree(tmp_path: Path):
    pid_file = tmp_path / "pids.txt"
    child = tmp_path / "child.py"
    child.write_text(
        "import os, subprocess, sys, time\n"
        "from pathlib import Path\n"
        "grandchild = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "Path(sys.argv[1]).write_text(f'{os.getpid()} {grandchild.pid}')\n"
        "time.sleep(60)\n",
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(subprocess.TimeoutExpired):
        proc.run_command([sys.executable, str(child), str(pid_file)], timeout_s=2)
    pids = [int(part) for part in pid_file.read_text(encoding="utf-8").split()]

    def alive(pid: int) -> bool:
        try:
            p = psutil.Process(pid)
            return p.is_running() and p.status() != psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return False

    deadline = time.monotonic() + 5
    while any(alive(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not any(alive(pid) for pid in pids)


def test_baseline_pytest_ignores_outer_config_and_addopts(tmp_path: Path):
    outer = tmp_path / "outer"
    outer.mkdir()
    (outer / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["missing"]\naddopts = "--doctest-modules"\n',
        encoding="utf-8",
        newline="\n",
    )
    repo_dir = outer / ".work" / "demo" / "repo"
    (repo_dir / "demo").mkdir(parents=True)
    (repo_dir / "tests").mkdir()
    (repo_dir / "pytest.ini").write_text("[pytest]\naddopts = --doctest-modules\n", encoding="utf-8", newline="\n")
    (repo_dir / "demo" / "__init__.py").write_text(
        '"""\n>>> add(1, 2)\n3\n"""\n\n\ndef add(a, b):\n    return a + b\n',
        encoding="utf-8",
        newline="\n",
    )
    (repo_dir / "tests" / "test_demo.py").write_text(
        "import pathlib\nimport sys\n\n"
        "sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))\n\n"
        "import pytest\n\nfrom demo import add\n\n\n"
        "def test_add():\n    assert add(2, 3) == 5\n\n\n"
        "@pytest.mark.parametrize('sep', ['\\u2028'])\n"
        "def test_unicode(sep):\n    assert len(sep) == 1\n",
        encoding="utf-8",
        newline="\n",
    )
    report = baseline._run_pytest(Path(sys.executable), repo_dir, [], 60)
    assert report["returncode"] == 0
    assert report["collect_errors"] == []
    assert set(report["results"]) == {
        "tests/test_demo.py::test_add",
        "tests/test_demo.py::test_unicode[\\u2028]",
    }
    assert all(outcome == "passed" for outcome in report["results"].values())


def test_sample_run_writes_manifest_with_fake_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "evalroot"
    _patch_store(monkeypatch, root)
    monkeypatch.setattr(store, "venv_python", lambda name: Path(sys.executable))
    body = "".join(f"    y += {i}\n" for i in range(6))
    source = f"def covered(x):\n    y = x\n{body}    return y\n"
    upstream = tmp_path / "upstream"
    sha = _init_repo(upstream, {"demo/__init__.py": source})
    toml_path = root / "repos.toml"
    _write_repos_toml(toml_path, "demo", upstream.as_uri(), sha)
    monkeypatch.setattr(clone, "REPOS", toml_path)
    repo_dir = store.repo_dir("demo")
    clone.clone_commit(upstream.as_uri(), sha, repo_dir)

    lines = source.splitlines()
    contexts = {str(i): ["tests/test_demo.py::test_covered|run"] for i in range(2, len(lines) + 1)}
    cov = {"files": {"demo/__init__.py": {"executed_lines": list(range(1, len(lines) + 1)), "contexts": contexts}}}

    def fake_suite(name, spec, rdir, py, log):
        return {"status": "ok", "suite": "pass", "pytest_rc": 0, "coverage": cov}

    monkeypatch.setattr(sample, "run_suite_and_coverage", fake_suite)
    counts = sample.run(log=lambda _: None)
    assert counts["sampled"] == 1
    records = store.read(store.MANIFEST)
    assert len(records) == 1
    rec = records[0]
    assert rec["kind"] == "function"
    assert rec["id"] == "demo::demo/__init__.py::covered"
    assert rec["tests"] == ["tests/test_demo.py::test_covered"]
    assert rec["start"] == 1 and rec["end"] == len(lines)

    skipped = sample.run(log=lambda _: None)
    assert skipped["skipped"] == 1 and skipped["sampled"] == 0


def test_run_corpus_logs_missing_stages_and_prints_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "evalroot"
    _patch_store(monkeypatch, root)
    real_import = run_corpus.importlib.import_module

    def import_without_stages(name, *args, **kwargs):
        if name in ("eval.refactor", "eval.mutate"):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(run_corpus.importlib, "import_module", import_without_stages)
    results = run_corpus.run_all(stages=["refactor", "mutate"], force=False, limit=None)
    assert results["refactor"] == {"skipped": "module missing"}
    assert results["mutate"] == {"skipped": "module missing"}
    logs = list(store.LOGS.glob("run-*.log"))
    assert len(logs) == 1
    text = logs[0].read_text(encoding="utf-8")
    assert "module eval.refactor is not available" in text
    assert all(line.startswith("[") for line in text.splitlines())
    assert text.splitlines()[0].startswith("[") and "run_corpus:" in text.splitlines()[0]

    store.replace_kind(
        "function",
        [{"id": "demo::demo/mod.py::f", "repo": "demo", "commit": "a" * 40, "path": "demo/mod.py", "qualname": "f", "start": 1, "end": 8, "lines": 8, "tests": ["t::x"]}],
        path=store.MANIFEST,
    )
    store.replace_kind(
        "refactor",
        [{"id": "demo::demo/mod.py::f#r1", "function": "demo::demo/mod.py::f", "model": "m", "generator": "fireworks-router", "diff": "refactors/a.diff", "imports": True}],
        path=store.MANIFEST,
    )
    store.upsert(store.BASELINE, [{"id": "demo::demo/mod.py::f#r1", "status": "caught", "failed": ["t::x"], "elapsed_s": 0.1}])
    lines: list[str] = []
    status = run_corpus.print_status(out=lines.append)
    joined = "\n".join(lines)
    assert "function: 1" in joined
    assert "caught: 1" in joined
    assert "demo: functions=1 refactors=1 mutants=0 pass=0 caught=1" in joined
    assert status["kinds"]["function"] == 1

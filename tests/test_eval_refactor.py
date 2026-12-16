"""Offline tests for eval.refactor and eval.mutate (FakeClient only)."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from eval import mutate, refactor, store
from seam_diff.llm import FakeClient, LLMError

UTIL_LINES = [
    "import re",
    "",
    "",
    "def clamp(value: int, limit: int = 10) -> int:",
    "    if value < 0:",
    "        return 0",
    "    if value > limit:",
    "        return limit",
    "    return value",
    "",
    "",
    "def shout(text: str) -> str:",
    "    cleaned = text.strip()",
    '    if cleaned == "":',
    '        raise ValueError("empty")',
    "    return cleaned.upper()",
]

CLAMP_R1 = """```python
def clamp(value: int, limit: int = 10) -> int:
    result = value
    if result < 0:
        result = 0
    elif result > limit:
        result = limit
    return result
```"""

CLAMP_R2 = """```python
def clamp(value: int, limit: int = 10) -> int:
    return max(0, min(value, limit))
```"""

CLAMP_R3 = """```python
def clamp(value: int, limit: int = 10) -> int:
    bounded = value
    bounded = 0 if bounded < 0 else bounded
    if bounded > limit:
        bounded = limit
    return bounded
```"""

SHOUT_R1 = """<think>the caller wants the text cleaned first</think>
```python
def shout(text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("empty")
    return cleaned.upper()
```"""

SHOUT_R2 = """```python
def shout(text: str) -> str:
    cleaned: str = text.strip()
    if cleaned == "":
        raise ValueError("empty")
    shouted = cleaned.upper()
    return shouted
```"""

SHOUT_R3 = """```
def shout(text: str) -> str:
    cleaned = text.strip()
    if len(cleaned) == 0:
        raise ValueError("empty")
    return cleaned.upper()
```"""


def _span(lines, name):
    start = next(i for i, line in enumerate(lines) if line.startswith(f"def {name}(")) + 1
    end = start
    for i in range(start, len(lines)):
        if lines[i].strip():
            end = i + 1
        elif i + 1 < len(lines) and lines[i + 1].startswith("def "):
            break
    return start, end


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    eval_dir = tmp_path / "eval"
    eval_dir.mkdir()
    work = tmp_path / ".work"
    monkeypatch.setattr(store, "MANIFEST", eval_dir / "manifest.jsonl")
    monkeypatch.setattr(store, "WORK", work)
    repo = store.repo_dir("demo")
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "util.py").write_text("\n".join(UTIL_LINES) + "\n", encoding="utf-8")

    records = []
    for name in ("clamp", "shout"):
        start, end = _span(UTIL_LINES, name)
        records.append({
            "kind": "function",
            "id": f"demo::pkg/util.py::{name}",
            "repo": "demo",
            "commit": "0" * 40,
            "path": "pkg/util.py",
            "qualname": name,
            "start": start,
            "end": end,
            "lines": end - start + 1,
            "tests": [],
        })
    store.write(store.MANIFEST, records)
    return {"eval_dir": eval_dir, "repo": repo, "work": work}


def _git_apply_check(repo: Path, diff_file: Path, *git_args: str):
    git = shutil.which("git")
    if git is None:
        pytest.skip("git not available")
    result = subprocess.run(
        [git, *git_args, "apply", "--check", str(diff_file)],
        cwd=str(repo),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _refactor_recs():
    return [r for r in store.read(store.MANIFEST) if r.get("kind") == "refactor"]


def _mutant_recs():
    return [r for r in store.read(store.MANIFEST) if r.get("kind") == "mutant"]


def _single_function_corpus(corpus, source: str, name: str):
    (corpus["repo"] / "pkg" / "util.py").write_text(source, encoding="utf-8", newline="\n")
    lines = source.split("\n")
    start, end = _span(lines, name)
    store.write(store.MANIFEST, [{
        "kind": "function",
        "id": f"demo::pkg/util.py::{name}",
        "repo": "demo",
        "commit": "0" * 40,
        "path": "pkg/util.py",
        "qualname": name,
        "start": start,
        "end": end,
        "lines": end - start + 1,
        "tests": [],
    }])


def test_three_refactors_with_valid_diffs(corpus):
    original = (corpus["repo"] / "pkg" / "util.py").read_text(encoding="utf-8")
    client = FakeClient([CLAMP_R1, CLAMP_R2, CLAMP_R3, SHOUT_R1, SHOUT_R2, SHOUT_R3])
    logs: list[str] = []
    counts = refactor.run(client=client, log=logs.append)

    assert counts["refactors"] == 6
    recs = _refactor_recs()
    assert len(recs) == 6
    assert all(r["imports"] is True for r in recs)
    assert all(r["generator"] == "fireworks-router" for r in recs)
    assert all(r["model"] == "fake-model" for r in recs)
    for rec in recs:
        diff_file = corpus["eval_dir"] / "refactors" / Path(rec["diff"]).name
        assert diff_file.exists()
        text = diff_file.read_text(encoding="utf-8")
        assert "\r" not in text
        assert text.startswith("--- a/pkg/util.py\n+++ b/pkg/util.py\n")
        _git_apply_check(corpus["repo"], diff_file)
    # The clone file is restored byte-for-byte after each import check.
    assert (corpus["repo"] / "pkg" / "util.py").read_text(encoding="utf-8") == original


def test_renamed_or_changed_signature_rejected(corpus):
    renamed = """```python
def bound(value: int, limit: int = 10) -> int:
    return max(0, min(value, limit))
```"""
    changed_sig = """```python
def clamp(value: int, ceiling: int = 10) -> int:
    return max(0, min(value, ceiling))
```"""
    client = FakeClient([renamed, changed_sig, CLAMP_R2] + [SHOUT_R1, SHOUT_R2, SHOUT_R3])
    logs: list[str] = []
    # limit=1 keeps this to the clamp function so only 3 replies are needed.
    refactor.run(client=client, log=logs.append, limit=1)
    recs = [r for r in _refactor_recs() if r["function"].endswith("::clamp")]
    assert [r["id"] for r in recs] == ["demo::pkg/util.py::clamp#r3"]
    assert any("renamed" in line for line in logs)
    assert any("parameter list" in line for line in logs)


def test_identical_reply_retried_once(corpus):
    identical = "```python\n" + "\n".join(UTIL_LINES[3:9]) + "\n```"
    client = FakeClient([identical, CLAMP_R1, CLAMP_R2, CLAMP_R3])
    logs: list[str] = []
    refactor.run(client=client, log=logs.append, limit=1)
    recs = [r for r in _refactor_recs() if r["function"].endswith("::clamp")]
    assert len(recs) == 3
    # r1 identical + its retry + r2 + r3.
    assert len(client.calls) == 4
    assert any("identical" in line for line in logs)
    retry = client.calls[1]
    assert retry[-1]["role"] == "user" and retry[-1]["content"] == refactor.IDENTICAL_NUDGE
    assert retry[-2] == {"role": "assistant", "content": identical}


def test_idempotence_second_run_makes_no_calls(corpus):
    client = FakeClient([CLAMP_R1, CLAMP_R2, CLAMP_R3, SHOUT_R1, SHOUT_R2, SHOUT_R3])
    refactor.run(client=client, log=lambda msg: None)
    calls_after_first = len(client.calls)
    counts = refactor.run(client=client, log=lambda msg: None)
    assert len(client.calls) == calls_after_first
    assert counts["refactors"] == 0


def test_no_key_gives_clean_skip(corpus, monkeypatch):
    monkeypatch.delenv("FIREWORKS_API_KEY", raising=False)
    logs: list[str] = []
    counts = refactor.run(client=None, log=logs.append)
    assert "no FIREWORKS_API_KEY, refactor stage skipped" in logs
    assert counts == {"functions": 0, "refactors": 0, "skipped": 0, "failed": 0}
    assert _refactor_recs() == []


def test_mutate_writes_one_mutant_per_importing_refactor(corpus):
    client = FakeClient([CLAMP_R1, CLAMP_R2, CLAMP_R3, SHOUT_R1, SHOUT_R2, SHOUT_R3])
    refactor.run(client=client, log=lambda msg: None)
    logs: list[str] = []
    counts = mutate.run(log=logs.append)
    assert counts["mutants"] == 6, logs

    recs = [r for r in store.read(store.MANIFEST) if r.get("kind") == "mutant"]
    assert len(recs) == 6
    refactor_recs = _refactor_recs()
    assert {r["refactor"] for r in recs} == {r["id"] for r in refactor_recs if r["imports"]}
    from tools.mutants import OPERATORS

    assert all(r["operator"] in OPERATORS for r in recs)
    for rec in recs:
        diff_file = corpus["eval_dir"] / "mutants" / Path(rec["diff"]).name
        assert diff_file.exists()
        _git_apply_check(corpus["repo"], diff_file)

    # Idempotent: a second run writes nothing new.
    counts2 = mutate.run(log=lambda msg: None)
    assert counts2["mutants"] == 0
    assert len([r for r in store.read(store.MANIFEST) if r.get("kind") == "mutant"]) == 6


def test_import_check_strips_fireworks_key(corpus, monkeypatch):
    monkeypatch.setenv("FIREWORKS_API_KEY", "test-secret")
    captured = {}

    class _Result:
        returncode = 0

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        return _Result()

    monkeypatch.setattr(refactor.subprocess, "run", fake_run)
    ok = refactor._check_imports("demo", "pkg/util.py", "import re\n", lambda msg: None)
    assert ok is True
    assert refactor.KEY_ENV not in captured["env"]


def test_non_utf8_source_skipped_and_stage_continues(corpus):
    bad = corpus["repo"] / "pkg" / "bad.py"
    bad.write_bytes(b"# \xff\xfe\ndef bad():\n    return 1\n")
    records = store.read(store.MANIFEST)
    bad_func = {
        "kind": "function",
        "id": "demo::pkg/bad.py::bad",
        "repo": "demo",
        "commit": "0" * 40,
        "path": "pkg/bad.py",
        "qualname": "bad",
        "start": 1,
        "end": 2,
        "lines": 2,
        "tests": [],
    }
    store.write(store.MANIFEST, [bad_func] + records)
    logs: list[str] = []
    client = FakeClient([CLAMP_R1, CLAMP_R2, CLAMP_R3])
    counts = refactor.run(client=client, log=logs.append, limit=2)
    assert counts["functions"] == 2
    assert counts["failed"] == 1
    assert counts["refactors"] == 3
    assert any("demo::pkg/bad.py::bad" in line for line in logs)


def test_pep263_cookie_source_is_read(corpus):
    source = (
        "# -*- coding: latin-1 -*-\n"
        "# caf\xe9\n"
        "\n"
        "def clamp(value: int, limit: int = 10) -> int:\n"
        "    if value < 0:\n"
        "        return 0\n"
        "    if value > limit:\n"
        "        return limit\n"
        "    return value\n"
    )
    data = source.encode("latin-1")
    util = corpus["repo"] / "pkg" / "util.py"
    util.write_bytes(data)
    store.write(store.MANIFEST, [{
        "kind": "function",
        "id": "demo::pkg/util.py::clamp",
        "repo": "demo",
        "commit": "0" * 40,
        "path": "pkg/util.py",
        "qualname": "clamp",
        "start": 4,
        "end": 9,
        "lines": 6,
        "tests": [],
    }])
    client = FakeClient([CLAMP_R1, CLAMP_R2, CLAMP_R3])
    counts = refactor.run(client=client, log=lambda msg: None)
    assert counts["refactors"] == 3
    assert all(r["imports"] is True for r in _refactor_recs())
    assert util.read_bytes() == data
    mutate_counts = mutate.run(log=lambda msg: None)
    assert mutate_counts["mutants"] == 3


def test_decorator_reply_rejected(corpus):
    decorated = """```python
@staticmethod
def clamp(value: int, limit: int = 10) -> int:
    return max(0, min(value, limit))
```"""
    client = FakeClient([decorated, CLAMP_R2, CLAMP_R3])
    logs: list[str] = []
    refactor.run(client=client, log=logs.append, limit=1)
    recs = [r for r in _refactor_recs() if r["function"].endswith("::clamp")]
    assert [r["id"] for r in recs] == ["demo::pkg/util.py::clamp#r2", "demo::pkg/util.py::clamp#r3"]
    assert any("decorator" in line for line in logs)


def test_extract_uses_last_valid_fenced_block(corpus):
    first = CLAMP_R2.split("```python\n", 1)[1].rsplit("```", 1)[0]
    second = CLAMP_R1.split("```python\n", 1)[1].rsplit("```", 1)[0]
    reply = f"```python\n{first}```\n\n```python\n{second}```"
    client = FakeClient([reply, CLAMP_R2, CLAMP_R3])
    refactor.run(client=client, log=lambda msg: None, limit=1)
    diff_file = corpus["eval_dir"] / "refactors" / "demo_pkg_util.py_clamp__r1.diff"
    text = diff_file.read_text(encoding="utf-8")
    assert "result = value" in text


def test_extract_fallback_reason_is_last_block(corpus):
    renamed = """```python
def bound(value: int, limit: int = 10) -> int:
    return max(0, min(value, limit))
```"""
    changed_sig = """```python
def clamp(value: int, ceiling: int = 10) -> int:
    return max(0, min(value, ceiling))
```"""
    client = FakeClient([renamed + "\n" + changed_sig, CLAMP_R2, CLAMP_R3])
    logs: list[str] = []
    refactor.run(client=client, log=logs.append, limit=1)
    assert any("parameter list" in line for line in logs)


def test_form_feed_and_unicode_separator_keep_ast_line_numbers(corpus):
    source = (
        "# note\x0cmore\u2028tail\n"
        "def clamp(value: int, limit: int = 10) -> int:\n"
        "    if value < 0:\n"
        "        return 0\n"
        "    if value > limit:\n"
        "        return limit\n"
        "    return value\n"
    )
    (corpus["repo"] / "pkg" / "util.py").write_bytes(source.encode("utf-8"))
    store.write(store.MANIFEST, [{
        "kind": "function",
        "id": "demo::pkg/util.py::clamp",
        "repo": "demo",
        "commit": "0" * 40,
        "path": "pkg/util.py",
        "qualname": "clamp",
        "start": 2,
        "end": 7,
        "lines": 6,
        "tests": [],
    }])
    client = FakeClient([CLAMP_R1, CLAMP_R2, CLAMP_R3])
    counts = refactor.run(client=client, log=lambda msg: None)
    assert counts["refactors"] == 3
    for rec in _refactor_recs():
        _git_apply_check(corpus["repo"], corpus["eval_dir"] / "refactors" / Path(rec["diff"]).name)
    mutate_counts = mutate.run(log=lambda msg: None)
    assert mutate_counts["mutants"] == 3
    for rec in _mutant_recs():
        _git_apply_check(corpus["repo"], corpus["eval_dir"] / "mutants" / Path(rec["diff"]).name)


def test_run_uses_seam_fast_model_env(corpus, monkeypatch):
    monkeypatch.setenv("SEAM_FAST_MODEL", "custom-fast-model")
    seen = {}

    def fake_client_from_env(model):
        seen["model"] = model
        return FakeClient([])

    monkeypatch.setattr(refactor, "client_from_env", fake_client_from_env)
    refactor.run(client=None, log=lambda msg: None, limit=0)
    assert seen["model"] == "custom-fast-model"


def test_mutate_skips_candidate_reverting_to_base(corpus):
    source = "def flip(text: str) -> int:\n    if len(text) > 0:\n        return len(text.strip())\n    return 0\n"
    _single_function_corpus(corpus, source, "flip")
    reply = """```python
def flip(text: str) -> int:
    if len(text) >= 0:
        return len(text.strip())
    return 0
```"""
    refactor.run(client=FakeClient([reply, reply, reply]), log=lambda msg: None)
    counts = mutate.run(log=lambda msg: None)
    assert counts["mutants"] == 3
    for rec in _mutant_recs():
        assert rec["operator"] == "strip_variant"
        diff_file = corpus["eval_dir"] / "mutants" / Path(rec["diff"]).name
        assert diff_file.read_text(encoding="utf-8").strip()
        _git_apply_check(corpus["repo"], diff_file)


def test_mutate_counts_no_mutants_when_only_candidate_reverts_to_base(corpus):
    source = "def positive(x: int) -> bool:\n    return x > 0\n"
    _single_function_corpus(corpus, source, "positive")
    reply = """```python
def positive(x: int) -> bool:
    return x >= 0
```"""
    refactor.run(client=FakeClient([reply, reply, reply]), log=lambda msg: None)
    counts = mutate.run(log=lambda msg: None)
    assert counts["no_mutants"] == 3
    assert counts["mutants"] == 0
    assert _mutant_recs() == []
    mutant_dir = corpus["eval_dir"] / "mutants"
    assert not mutant_dir.exists() or not list(mutant_dir.glob("*.diff"))


def test_mutate_force_reproduces_first_run(corpus):
    client = FakeClient([CLAMP_R1, CLAMP_R2, CLAMP_R3, SHOUT_R1, SHOUT_R2, SHOUT_R3])
    refactor.run(client=client, log=lambda msg: None)
    first = mutate.run(log=lambda msg: None)
    assert first["mutants"] == 6
    recs1 = _mutant_recs()
    diffs1 = {
        r["id"]: (corpus["eval_dir"] / "mutants" / Path(r["diff"]).name).read_bytes()
        for r in recs1
    }
    second = mutate.run(force=True, log=lambda msg: None)
    assert second["mutants"] == 6
    recs2 = _mutant_recs()
    diffs2 = {
        r["id"]: (corpus["eval_dir"] / "mutants" / Path(r["diff"]).name).read_bytes()
        for r in recs2
    }
    assert recs2 == recs1
    assert diffs2 == diffs1


def test_resolve_diff_prefers_manifest_eval_dir(tmp_path, monkeypatch):
    eval_dir = tmp_path / "eval"
    (eval_dir / "refactors").mkdir(parents=True)
    good = eval_dir / "refactors" / "x.diff"
    good.write_text("good", encoding="utf-8")
    decoy_dir = tmp_path / "cwd"
    (decoy_dir / "eval" / "refactors").mkdir(parents=True)
    (decoy_dir / "eval" / "refactors" / "x.diff").write_text("decoy", encoding="utf-8")
    monkeypatch.setattr(store, "MANIFEST", eval_dir / "manifest.jsonl")
    monkeypatch.chdir(decoy_dir)
    assert mutate._resolve_diff("eval/refactors/x.diff", "refactors") == good
    assert mutate._resolve_diff(str(good), "refactors") == good
    assert mutate._resolve_diff("eval/refactors/missing.diff", "refactors") is None


class _RaisingClient:
    model = "fake-model"

    def __init__(self, message: str):
        self.message = message
        self.calls = 0

    def chat(self, messages, **kwargs):
        self.calls += 1
        raise LLMError(self.message)


@pytest.mark.parametrize("message", ["HTTP 400: bad request", "HTTP 429: rate limited", "request failed: boom"])
def test_chat_makes_one_call_and_leaves_retries_to_the_client(message):
    client = _RaisingClient(message)
    logs: list[str] = []
    assert refactor._chat(client, [], 0.2, logs.append, "lbl") is None
    assert client.calls == 1
    assert logs and message in logs[0]


def test_diff_headers_normalize_backslashes():
    diff = refactor._unified_diff(["a"], ["b"], "pkg\\util.py")
    assert diff.startswith("--- a/pkg/util.py\n+++ b/pkg/util.py\n")


def test_crlf_source_diffs_apply_with_git(corpus):
    original = ("\r\n".join(UTIL_LINES) + "\r\n").encode("utf-8")
    util = corpus["repo"] / "pkg" / "util.py"
    util.write_bytes(original)
    client = FakeClient([CLAMP_R1, CLAMP_R2, CLAMP_R3, SHOUT_R1, SHOUT_R2, SHOUT_R3])
    counts = refactor.run(client=client, log=lambda msg: None)
    assert counts["refactors"] == 6
    assert util.read_bytes() == original
    for rec in _refactor_recs():
        diff_file = corpus["eval_dir"] / "refactors" / Path(rec["diff"]).name
        assert b"\r\n" in diff_file.read_bytes()
        _git_apply_check(corpus["repo"], diff_file)
        _git_apply_check(corpus["repo"], diff_file, "-c", "core.autocrlf=false")
    mutate_counts = mutate.run(log=lambda msg: None)
    assert mutate_counts["mutants"] == 6
    for rec in _mutant_recs():
        diff_file = corpus["eval_dir"] / "mutants" / Path(rec["diff"]).name
        assert b"\r\n" in diff_file.read_bytes()
        _git_apply_check(corpus["repo"], diff_file)
        _git_apply_check(corpus["repo"], diff_file, "-c", "core.autocrlf=false")


def test_mutate_bad_source_skipped_and_stage_continues(corpus):
    client = FakeClient([CLAMP_R1, CLAMP_R2, CLAMP_R3, SHOUT_R1, SHOUT_R2, SHOUT_R3])
    refactor.run(client=client, log=lambda msg: None)
    bad = corpus["repo"] / "pkg" / "bad.py"
    bad.write_bytes(b"# \xff\ndef bad():\n    return 1\n")
    records = store.read(store.MANIFEST)
    records.append({
        "kind": "function",
        "id": "demo::pkg/bad.py::bad",
        "repo": "demo",
        "commit": "0" * 40,
        "path": "pkg/bad.py",
        "qualname": "bad",
        "start": 1,
        "end": 2,
        "lines": 2,
        "tests": [],
    })
    records.append({
        "kind": "refactor",
        "id": "demo::pkg/bad.py::bad#r1",
        "function": "demo::pkg/bad.py::bad",
        "model": "fake-model",
        "generator": "fireworks-router",
        "diff": "eval/refactors/missing.diff",
        "imports": True,
    })
    store.write(store.MANIFEST, records)
    logs: list[str] = []
    counts = mutate.run(log=logs.append)
    assert counts["failed"] == 1
    assert counts["mutants"] == 6
    assert any("demo::pkg/bad.py::bad#r1" in line for line in logs)


def test_refactor_unexpected_error_continues(corpus, monkeypatch):
    original_validate = refactor._validate

    def flaky(code, orig):
        if orig.name == "clamp":
            raise RuntimeError("boom")
        return original_validate(code, orig)

    monkeypatch.setattr(refactor, "_validate", flaky)
    client = FakeClient([CLAMP_R1, SHOUT_R1, SHOUT_R2, SHOUT_R3])
    logs: list[str] = []
    counts = refactor.run(client=client, log=logs.append)
    assert counts["failed"] == 1
    assert counts["refactors"] == 3
    assert any("demo::pkg/util.py::clamp" in line and "boom" in line for line in logs)


def test_mutate_unexpected_error_continues(corpus, monkeypatch):
    client = FakeClient([CLAMP_R1, CLAMP_R2, CLAMP_R3, SHOUT_R1, SHOUT_R2, SHOUT_R3])
    refactor.run(client=client, log=lambda msg: None)
    original_resolve = mutate._resolve_diff
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("kaboom")
        return original_resolve(*args, **kwargs)

    monkeypatch.setattr(mutate, "_resolve_diff", flaky)
    logs: list[str] = []
    counts = mutate.run(log=logs.append)
    assert counts["failed"] == 1
    assert counts["mutants"] == 5
    assert any("kaboom" in line for line in logs)

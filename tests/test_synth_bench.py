"""Offline tests for tools/synth_bench.py. No model calls: synthesize is faked."""
from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path

import pytest

import seam_diff.probe
import seam_diff.synth
from seam_diff.config import fast_model
from seam_diff.llm import FakeClient, Reply
from seam_diff.model import Config, Strategy
from seam_diff.probe import ProbeResult
from seam_diff.strategy import NoStrategy, StrategyPlan
from seam_diff.synth import RoundRecord, SynthContext, SynthOutcome
from tools import synth_bench


def _plan(rounds: int = 1, rejection: float = 0.05, model: str = "fake-model") -> StrategyPlan:
    info = Strategy(
        source="model",
        expr="a=st.integers()",
        model=model,
        rounds=rounds,
        rejection_rate=rejection,
        cache_key="deadbeef",
    )
    return StrategyPlan(info=info)


def _round(i: int, latency: float = 0.5, *, probe: bool = True,
           rejection: float = 0.05, branch: float | None = 90.0) -> RoundRecord:
    return RoundRecord(
        round=i,
        exprs={"a": "st.integers()"} if i == 0 else {},
        error=None,
        probe=(
            ProbeResult(inputs_run=100, rejected=round(rejection * 100),
                        branch_pct=branch)
            if probe else None
        ),
        latency_s=latency,
    )


def _record(**over) -> dict:
    base = {
        "name": "f", "id": "bm/f.py::f", "path": "bm/f.py",
        "valid": True, "rejection_rate": 0.05, "branch_pct": 90.0,
        "rounds": 0, "model_calls": 1, "latencies_s": [0.5],
        "models": ["m"], "expr": "a=st.integers()", "cache_hit": False,
        "elapsed_s": 1.0, "error": None,
    }
    base.update(over)
    return base


# --- pure pieces ---------------------------------------------------------------

def test_percentile_nearest_rank():
    assert synth_bench.percentile([1, 2, 3, 4], 50) == 2
    assert synth_bench.percentile([float(i) for i in range(1, 101)], 95) == 95.0
    assert synth_bench.percentile([5], 95) == 5
    assert synth_bench.percentile([1.0, 2.0, 3.0], 50) == 2.0
    assert synth_bench.percentile([], 50) is None
    assert synth_bench.percentile([None, 7.0], 50) == 7.0


def test_seed_for_key_fallback():
    # seam_diff.synth.seed_for does not exist yet; the fallback is int(key[:8], 16).
    assert synth_bench._seed_for_key("0123456789abcdef") == 0x01234567


def test_mutated_source_keeps_docstring_and_adds_noop():
    src = 'def f(x):\n    """Doc."""\n    return x\n'
    out = synth_bench.mutated_source(src)
    assert out is not None
    func = ast.parse(out).body[0]
    assert isinstance(func.body[0], ast.Expr)  # docstring still first
    assert isinstance(func.body[1], ast.Assign)  # _ = None second
    assert synth_bench.mutated_source("x = 1\n") is None
    assert synth_bench.mutated_source("def broken(:\n") is None


def test_summarize_counts_histogram_and_models():
    records = [
        _record(rounds=0, elapsed_s=1.0, latencies_s=[0.5], models=["m1"]),
        _record(rounds=2, elapsed_s=3.0, latencies_s=[0.5, 0.7, 0.9],
                models=["m1", "m2"], expr="b=st.text()"),
        _record(valid=False, rounds=3, expr=None, error="gave up",
                elapsed_s=5.0, latencies_s=[0.5, 0.5, 0.5, 0.5], models=["m2"]),
    ]
    s = synth_bench.summarize(records)
    assert s["functions"] == 3
    assert s["valid"] == 2
    assert s["valid_rate"] == pytest.approx(2 / 3)
    assert s["p50_elapsed_s"] == 3.0
    assert s["p95_elapsed_s"] == 5.0
    assert s["p50_call_latency_s"] == 0.5
    assert s["rounds_histogram"] == {"0": 1, "1": 0, "2": 1, "3": 0, "failed": 1}
    assert sum(s["rounds_histogram"][k] for k in ("0", "1", "2", "3")) == s["valid"]
    assert s["models"] == ["m1", "m2"]
    assert s["exit_check"] == "FAIL"  # 66.7% valid < 80%


def test_invalid_plan_lands_in_failed_bucket():
    # A plan that built fine but rejected 70% of inputs is not valid, so it
    # must not be counted in a rounds bucket.
    records = [
        _record(valid=False, rejection_rate=0.7, rounds=2, expr="a=st.integers()",
                error="rejection_rate 0.700 is not < 0.5"),
        _record(rounds=1),
    ]
    s = synth_bench.summarize(records)
    assert s["rounds_histogram"] == {"0": 0, "1": 1, "2": 0, "3": 0, "failed": 1}
    assert sum(s["rounds_histogram"][k] for k in ("0", "1", "2", "3")) == s["valid"] == 1


def test_chosen_probe_matches_rate_and_never_uses_errored_probe():
    ok0 = _round(0, branch=90.0)
    ok1 = _round(1, branch=None)  # None coverage counts as 100
    errored = RoundRecord(
        round=2, exprs={}, error=None,
        probe=ProbeResult(inputs_run=0, rejected=0, branch_pct=99.0,
                          error="Unsatisfiable: cannot draw"),
        latency_s=0.1)
    rounds = (ok0, ok1, errored)
    assert synth_bench.chosen_probe(rounds, 0.05) is ok1.probe
    assert synth_bench.chosen_probe(rounds, 0.7) is None
    assert synth_bench.chosen_probe(rounds, None) is None


def test_load_functions_skips_underscore_files_before_limit(tmp_path):
    d = tmp_path / "functions"
    d.mkdir()
    for name in ("__init__.py", "_private.py", "f01_add.py", "f02_clamp.py"):
        (d / name).write_text("def f(x):\n    return x\n",
                              encoding="utf-8", newline="\n")
    assert [n for n, _ in synth_bench._load_functions(d, 1)] == ["f01_add.py"]
    assert [n for n, _ in synth_bench._load_functions(d, None)] == [
        "f01_add.py", "f02_clamp.py"]


def test_exit_check_thresholds():
    passing = [_record() for _ in range(4)] + [
        _record(valid=False, expr=None, error="x", rounds=3)
    ]
    s = synth_bench.summarize(passing)
    assert s["valid_rate"] == pytest.approx(0.8)
    assert s["exit_check"] == "PASS"  # exactly 80% passes, p50 = 1.0 s < 8 s
    slow = [_record(elapsed_s=9.0) for _ in range(4)]
    assert synth_bench.summarize(slow)["exit_check"] == "FAIL"
    assert synth_bench.summarize([])["exit_check"] == "FAIL"


def test_format_report_is_ascii_and_has_exit_line():
    payload = {"summary": synth_bench.summarize([_record(), _record(valid=False, expr=None, rounds=3)])}
    text = synth_bench.format_report(payload)
    text.encode("ascii")  # raises when non-ASCII slips in
    assert "EXIT CHECK: validity >= 80% and p50 < 8 s: FAIL" in text
    assert "nearest-rank" in text
    assert "2 functions, 1 valid (50.0%)" in text


# --- end to end with fakes ------------------------------------------------------

def _write_functions(d: Path) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / "f01_add.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8", newline="\n")
    (d / "f02_clamp.py").write_text(
        'def clamp(x, lo, hi):\n    """Clamp."""\n'
        "    if x < lo:\n        return lo\n"
        "    if x > hi:\n        return hi\n"
        "    return x\n",
        encoding="utf-8", newline="\n")
    (d / "f03_maybe.py").write_text(
        "def maybe(x):\n    if x is None:\n        return 0\n    return x * 2\n",
        encoding="utf-8", newline="\n")


def test_run_bench_end_to_end_with_fakes(tmp_path, monkeypatch):
    fdir = tmp_path / "functions"
    _write_functions(fdir)
    ctx = SynthContext(signature="def f():", old_src="def f():\n    pass\n",
                       docstring=None)
    monkeypatch.setattr(seam_diff.synth, "gather_context",
                        lambda repo, sha, pair: ctx)
    monkeypatch.setattr(seam_diff.synth, "cache_key", lambda c: "0123456789abcdef")

    calls = []

    def fake_synthesize(pair, ctx, overrides, *, client, probe_fn, cache_dir, cfg):
        calls.append({"id": pair.id, "cache_dir": Path(cache_dir), "client": client})
        if pair.qualname == "maybe":
            return SynthOutcome(
                result=NoStrategy(detail="model gave up"),
                rounds=(RoundRecord(round=0, exprs=None, error="bad json",
                                    probe=None, latency_s=0.4),),
                cache_hit=False, elapsed_s=0.8)
        return SynthOutcome(
            result=_plan(rounds=1, rejection=0.05, model="fake-model"),
            rounds=(
                _round(0, 0.4, branch=90.0),
                _round(1, 0.6, branch=95.0),
            ),
            cache_hit=False, elapsed_s=1.2)

    monkeypatch.setattr(seam_diff.synth, "synthesize", fake_synthesize)

    out = tmp_path / "results.json"
    payload = synth_bench.run_bench(
        fdir, out=out, client=FakeClient(replies=[]), progress=lambda m: None)

    assert len(payload["records"]) == 3
    assert payload["summary"]["functions"] == 3
    assert payload["summary"]["valid"] == 2
    by_name = {r["name"]: r for r in payload["records"]}
    add = by_name["add"]
    assert add["valid"] is True
    assert add["rounds"] == 1
    assert add["model_calls"] == 2
    assert add["latencies_s"] == [0.4, 0.6]
    assert add["branch_pct"] == 95.0  # chosen probe: highest coverage among valid rounds
    assert add["rejection_rate"] == 0.05
    assert add["expr"] == "a=st.integers()"
    assert add["models"] == ["fake-model"]
    maybe = by_name["maybe"]
    assert maybe["valid"] is False
    assert maybe["error"] == "model gave up"
    assert maybe["expr"] is None

    cache_dirs = [c["cache_dir"] for c in calls]
    assert len(calls) == 3 and len(set(cache_dirs)) == 3  # fresh dir per function

    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["schema"] == "synth-bench/v1"
    for key in ("records", "summary", "timestamp", "repo_head_sha",
                "bench_base_sha", "bench_head_sha", "model_requested"):
        assert key in data
    assert "head_sha" not in data
    assert "base_sha" not in data
    assert data["bench_base_sha"] != data["bench_head_sha"]
    assert data["model_requested"] == fast_model(Config())
    assert data["summary"]["exit_check"] == "FAIL"  # 2/3 valid < 80%


class _EchoClient:
    model = "requested-model"

    def __init__(self) -> None:
        self.calls = 0

    def chat(self, messages, **kwargs):
        self.calls += 1
        return Reply(text="{}", model=f"server-model-{self.calls}",
                     latency_s=0.1 * self.calls)


def test_run_bench_models_from_every_call(tmp_path, monkeypatch):
    fdir = tmp_path / "functions"
    _write_functions(fdir)
    monkeypatch.setattr(seam_diff.synth, "gather_context",
                        lambda repo, sha, pair: SynthContext("s", "o", None))
    monkeypatch.setattr(seam_diff.synth, "cache_key", lambda c: "0123456789abcdef")

    def fake_synthesize(pair, ctx, overrides, *, client, probe_fn, cache_dir, cfg):
        client.chat([{"role": "user", "content": "ask"}])
        if pair.qualname == "maybe":
            return SynthOutcome(
                result=NoStrategy(detail="model gave up"),
                rounds=(_round(0, 0.3, probe=False),),
                cache_hit=False, elapsed_s=0.5)
        client.chat([{"role": "user", "content": "repair"}])
        return SynthOutcome(
            result=_plan(rounds=1, rejection=0.05, model="plan-model"),
            rounds=(_round(0, 0.2), _round(1, 0.3, branch=95.0)),
            cache_hit=False, elapsed_s=0.7)

    monkeypatch.setattr(seam_diff.synth, "synthesize", fake_synthesize)
    payload = synth_bench.run_bench(
        fdir, out=tmp_path / "o.json", client=_EchoClient(),
        progress=lambda m: None)
    by_name = {r["name"]: r for r in payload["records"]}
    add = by_name["add"]
    assert add["models"] == ["server-model-1", "server-model-2"]
    assert add["latencies_s"] == [0.1, 0.2]
    assert add["model_calls"] == 2
    assert add["rounds"] == 1
    assert add["valid"] is True
    maybe = by_name["maybe"]
    assert maybe["valid"] is False
    assert maybe["models"] == ["server-model-5"]
    assert maybe["model_calls"] == 1
    assert maybe["rounds"] == 0
    assert payload["summary"]["models"] == [
        f"server-model-{i}" for i in range(1, 6)]


def test_main_exits_2_without_api_key(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("FIREWORKS_API_KEY", raising=False)
    rc = synth_bench.main(["--functions", str(tmp_path / "f"),
                           "--out", str(tmp_path / "o.json")])
    assert rc == 2
    assert "FIREWORKS_API_KEY" in capsys.readouterr().err


def test_run_bench_missing_functions_dir(tmp_path):
    with pytest.raises(synth_bench.BenchError):
        synth_bench.run_bench(tmp_path / "nope", out=tmp_path / "o.json",
                              client=FakeClient(replies=[]),
                              progress=lambda m: None)


def test_run_bench_synthesize_exception_is_recorded(tmp_path, monkeypatch):
    fdir = tmp_path / "functions"
    _write_functions(fdir)
    monkeypatch.setattr(seam_diff.synth, "gather_context",
                        lambda repo, sha, pair: SynthContext("s", "o", None))
    monkeypatch.setattr(seam_diff.synth, "cache_key", lambda c: "00")

    def boom(*a, **k):
        raise RuntimeError("synth blew up")

    monkeypatch.setattr(seam_diff.synth, "synthesize", boom)
    payload = synth_bench.run_bench(
        fdir, limit=1, out=tmp_path / "o.json",
        client=FakeClient(replies=[]), progress=lambda m: None)
    rec = payload["records"][0]
    assert rec["valid"] is False
    assert "synth blew up" in rec["error"]
    assert payload["summary"]["rounds_histogram"]["failed"] == 1


# --- real synthesize once it lands ---------------------------------------------

def _still_stubbed() -> bool:
    for fn in (seam_diff.synth.gather_context, seam_diff.synth.cache_key, seam_diff.synth.synthesize,
               seam_diff.probe.probe):
        try:
            if "NotImplementedError" in inspect.getsource(fn):
                return True
        except (OSError, TypeError):
            return True
    return False


@pytest.mark.skipif(_still_stubbed(),
                    reason="seam_diff.synth / seam_diff.probe are still stubs")
def test_run_bench_real_synthesize_fake_client(tmp_path):
    fdir = tmp_path / "functions"
    fdir.mkdir()
    (fdir / "f01_add.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8", newline="\n")
    client = FakeClient(
        replies=lambda msgs: '{"a": "st.integers()", "b": "st.integers()"}')
    payload = synth_bench.run_bench(
        fdir, out=tmp_path / "results.json", client=client,
        progress=lambda m: None)
    assert len(payload["records"]) == 1
    assert "valid" in payload["records"][0]
    assert payload["records"][0]["model_calls"] >= 0

"""Probe runs against a real worker pool. See docs/CONTRACTS.md section 11.3."""
from __future__ import annotations

import ast
from dataclasses import replace

import pytest

from seam_diff.model import Config, FunctionPair, Observation, Span
from seam_diff.pool import CovStats, LoadResult, WorkerError, WorkerPool
from seam_diff.probe import probe
from seam_diff.strategy import StrategyPlan, build_plan

MODULE_SRC = '''def classify(x: int) -> int:
    if x < 0:
        raise ValueError("negative")
    if x == 1000000:
        return 1
    return 0


def spin(x: int) -> int:
    while x == 7:
        pass
    return x


def touch(x: int) -> int:
    open("seam_probe_should_not_exist.txt", "w")
    return x
'''


def _pair_for(src: str, qualname: str, path: str = "mod.py") -> FunctionPair:
    tree = ast.parse(src)
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == qualname)
    lines = src.splitlines()
    old_src = "\n".join(lines[node.lineno - 1:node.end_lineno])
    span = Span(node.lineno, node.end_lineno)
    return FunctionPair(
        id=f"{path}::{qualname}", path=path, old_path=path, qualname=qualname,
        old_src=old_src, new_src=old_src, old_span=span, new_span=span,
        status="modified", signature_compat="same", callable_kind="function", complexity=1,
    )


def _plan(pair: FunctionPair, expr: str) -> StrategyPlan:
    plan = build_plan(pair, {"x": expr})
    assert isinstance(plan, StrategyPlan), plan
    return plan


@pytest.fixture(scope="module")
def pool(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("probe")
    base = root / "base"
    head = root / "head"
    for side in (base, head):
        side.mkdir()
        (side / "mod.py").write_text(MODULE_SRC, encoding="utf-8", newline="\n")
    with WorkerPool(base, head) as workers:
        yield workers


def test_counts_rejections_and_reports_unreached_branches(pool):
    pair = _pair_for(MODULE_SRC, "classify")
    plan = _plan(pair, "st.integers(min_value=-1000, max_value=1000)")
    cfg = Config(probe_examples=60, timeout_s=2.0)
    result = probe(pair, plan, pool.old, cfg, seed=123, n=60)
    assert result.error is None
    assert result.inputs_run == 60
    assert result.rejected > 0
    assert result.rejection_rate == result.rejected / result.inputs_run
    assert 1 <= len(result.rejected_samples) <= 3
    for sample in result.rejected_samples:
        assert sample.startswith("f(")
        assert "builtins.ValueError: negative" in sample
    assert result.branch_pct is not None and result.branch_pct < 100.0
    unreached = {(branch.line, branch.cond) for branch in result.unreached}
    line = MODULE_SRC.splitlines().index("    if x == 1000000:") + 1
    assert (line, "if x == 1000000:") in unreached


def test_unsatisfiable_strategy_gives_error_not_exception(pool):
    pair = _pair_for(MODULE_SRC, "classify")
    plan = _plan(pair, "st.nothing()")
    result = probe(pair, plan, pool.old, Config(probe_examples=20), seed=7)
    assert result.error is not None
    assert "Unsatisfiable" in result.error or "nothing" in result.error.lower()
    assert result.inputs_run == 0
    assert result.rejected == 0
    assert result.branch_pct is None


def test_timeouts_are_not_counted(pool):
    pair = _pair_for(MODULE_SRC, "spin")
    plan = _plan(pair, "st.sampled_from([7])")
    cfg = replace(Config(), probe_examples=1, timeout_s=0.2)
    result = probe(pair, plan, pool.old, cfg, seed=11, n=1)
    assert result.error is None
    assert result.inputs_run == 0
    assert result.rejected == 0
    assert result.rejection_rate == 1.0


def test_io_stops_the_probe_with_an_error(pool):
    pair = _pair_for(MODULE_SRC, "touch")
    plan = _plan(pair, "st.integers(min_value=0, max_value=3)")
    result = probe(pair, plan, pool.old, Config(probe_examples=5), seed=3)
    assert result.error is not None
    assert result.error.startswith("io_observed:")


class _SpanlessWorker:
    def __init__(self):
        self.starts = 0
        self.stops = 0

    def load(self, module, qualname):
        return LoadResult(ok=True)

    def cov_start(self, module):
        self.starts += 1

    def cov_stop(self, module, span):
        self.stops += 1
        return CovStats(branch_pct=100.0, arcs_total=0, arcs_hit=0, unreached=())

    def call(self, module, qualname, args, kwargs, seed, timeout_s):
        return Observation(kind="return")


class _FailingLoadWorker:
    def load(self, module, qualname):
        raise WorkerError("worker died")

    def cov_start(self, module):
        raise AssertionError("coverage should not start")

    def cov_stop(self, module, span):
        raise AssertionError("coverage should not stop")

    def call(self, *args, **kwargs):
        raise AssertionError("call should not run")


def test_missing_old_span_skips_coverage_start():
    pair = replace(_pair_for(MODULE_SRC, "classify"), old_span=None)
    plan = _plan(pair, "st.integers(min_value=-1000, max_value=1000)")
    worker = _SpanlessWorker()
    result = probe(pair, plan, worker, Config(probe_examples=5), seed=1, n=5)
    assert result.error is None
    assert result.inputs_run == 5
    assert result.branch_pct is None
    assert worker.starts == 0
    assert worker.stops == 0


def test_load_worker_error_returns_probe_error():
    pair = _pair_for(MODULE_SRC, "classify")
    plan = _plan(pair, "st.integers()")
    result = probe(pair, plan, _FailingLoadWorker(), Config(probe_examples=5), seed=1, n=5)
    assert result.error is not None
    assert "worker died" in result.error
    assert result.inputs_run == 0


def test_draw_time_strategy_error_returns_probe_error(pool):
    pair = _pair_for(MODULE_SRC, "classify")
    plan = _plan(pair, "st.just('a').map(lambda s: s * 10001)")
    result = probe(pair, plan, pool.old, Config(probe_examples=5), seed=3)
    assert result.error is not None
    assert "StrategyError" in result.error
    assert result.inputs_run == 0
    assert result.rejected == 0

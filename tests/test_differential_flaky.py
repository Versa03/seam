"""Flaky attribution in the differential run: an impure strategy must not blame the functions."""
from __future__ import annotations

import itertools

from hypothesis import strategies as st

from seam_diff.differential import run_function
from seam_diff.model import Config, Reason, Verdict
from seam_diff.strategy import CallArgs, Strategy, StrategyPlan, build_plan
from tests.test_differential import FakeWorker, MODULE, PURITY, cfg, make_pair


def _impure_plan():
    plan = StrategyPlan(info=Strategy(source="override", expr="impure"))

    def build():
        counter = itertools.count()
        strategy = st.integers(0, 3).map(lambda x: 1 if next(counter) == 0 else 0)
        return strategy.map(lambda x: CallArgs((x,), {}))

    object.__setattr__(plan, "_builder", build)
    return plan


def _old(x):
    return x


def _new(x):
    return x + 1 if x == 1 else x


def _pair():
    old_src = "def f(x: int) -> int:\n    return x\n"
    new_src = "def f(x: int) -> int:\n    return x + 1 if x == 1 else x\n"
    return make_pair(old_src, new_src, "f")


def _workers(old_fn=_old, new_fn=_new):
    return (FakeWorker({(MODULE, "f"): old_fn}),
            FakeWorker({(MODULE, "f"): new_fn}),
            FakeWorker({(MODULE, "f"): old_fn}))


def test_impure_strategy_with_deterministic_functions_is_divergence():
    pair = _pair()
    verdicts = []
    for run in range(5):
        plan = _impure_plan()
        result = run_function(pair, plan, *_workers(), cfg(), 1729 + run, PURITY)
        verdicts.append(result.verdict)
        assert result.verdict in (Verdict.DIVERGENCE, Verdict.NO_DIVERGENCE_FOUND), (
            result.verdict, result.reason, result.detail)
        if result.verdict == Verdict.DIVERGENCE:
            assert result.divergence is not None
            assert result.divergence.args_repr == ("1",)
            assert result.divergence.shrunk is False
            assert result.divergence.old.value_nf == ("int", "builtins.int", 1)
            assert result.divergence.new.value_nf == ("int", "builtins.int", 2)
            assert result.repro == "seam repro --receipt receipt.json --fn fx.py::f"
            assert result.coverage is not None
    assert Verdict.DIVERGENCE in verdicts, verdicts


def test_genuinely_nondeterministic_new_function_stays_nondeterministic():
    seen = set()

    def flaky_new(x):
        if x in seen:
            return x
        seen.add(x)
        return x + 1

    pair = _pair()
    plan = build_plan(pair, {"x": "st.integers(0, 3)"})
    result = run_function(pair, plan, *_workers(new_fn=flaky_new), cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE, (result.verdict, result.reason, result.detail)
    assert result.reason == Reason.NONDETERMINISTIC
    assert result.divergence is None


def test_reverify_requires_exact_observation_and_current_divergence():
    calls = {"n": 0}

    def old_fn(x):
        return 0.0

    def new_fn(x):
        calls["n"] += 1
        return 1.2e-6 if calls["n"] == 1 else (0.0 if calls["n"] == 2 else 0.8e-6)

    pair = make_pair("def f(x: int) -> float:\n    return 0.0\n",
                     "def f(x: int) -> float:\n    return 0.0\n", "f")
    result = run_function(pair, build_plan(pair, {"x": "st.just(0)"}),
                          FakeWorker({(MODULE, "f"): old_fn}),
                          FakeWorker({(MODULE, "f"): new_fn}),
                          FakeWorker({(MODULE, "f"): old_fn}),
                          Config(max_examples=10, min_inputs=1, self_check_inputs=1,
                                 float_tol=1e-6), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE, (result.verdict, result.reason, result.detail)
    assert result.reason == Reason.NONDETERMINISTIC
    assert result.divergence is None

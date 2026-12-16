"""Differential runs against an in-process FakeWorker. See docs/CONTRACTS.md section 6.

The FakeWorker mirrors the worker call contract: deepcopy of args/kwargs, seeded
random, plain call, and Observations built with a test-local normalizer that
follows the (tag, typename, payload) shape of docs/CONTRACTS.md section 2.
"""
from __future__ import annotations

import copy
import dataclasses
import random
import time
from dataclasses import dataclass

import pytest

from seam_diff.differential import run_function
from seam_diff.model import Config, FunctionPair, Observation, PurityReport, Reason, Span, Verdict
from seam_diff.strategy import StrategyPlan, build_plan

MODULE = "fx"


def nf(value):
    t = type(value)
    if value is None:
        return ("none", "NoneType", None)
    if t is bool:
        return ("bool", "builtins.bool", value)
    if t is int:
        return ("int", "builtins.int", value)
    if t is float:
        return ("float", "builtins.float", value)
    if t is complex:
        return ("complex", "builtins.complex", (value.real, value.imag))
    if t is str:
        return ("str", "builtins.str", value)
    if t is bytes:
        return ("bytes", "builtins.bytes", value)
    if t is bytearray:
        return ("bytes", "builtins.bytearray", bytes(value))
    if t is list:
        return ("list", "builtins.list", [nf(v) for v in value])
    if t is tuple:
        return ("tuple", "builtins.tuple", [nf(v) for v in value])
    if t is dict:
        pairs = sorted(((nf(k), nf(v)) for k, v in value.items()), key=lambda kv: repr(kv[0]))
        return ("dict", "builtins.dict", pairs)
    if t is set:
        return ("set", "builtins.set", sorted((nf(v) for v in value), key=repr))
    if t is frozenset:
        return ("frozenset", "builtins.frozenset", sorted((nf(v) for v in value), key=repr))
    return ("opaque", f"{t.__module__}.{t.__qualname__}", repr(value)[:200])


def _cap(text: str) -> str:
    return text[:2000]


@dataclass(frozen=True)
class FakeLoadResult:
    ok: bool
    error: str | None = None
    detail: str | None = None


@dataclass(frozen=True)
class FakeCovStats:
    branch_pct: float | None
    arcs_total: int
    arcs_hit: int
    unreached: tuple = ()


class FakeWorker:
    def __init__(self, functions, *, io_pred=None, timeout_pred=None):
        self.functions = functions
        self.io_pred = io_pred
        self.timeout_pred = timeout_pred
        self.calls = 0
        self.history: list[tuple[tuple, dict, int]] = []
        self.cov_modules: list[str] = []

    def load(self, module, qualname):
        if (module, qualname) in self.functions:
            return FakeLoadResult(ok=True)
        return FakeLoadResult(ok=False, error="not_found",
                              detail=f"no {qualname!r} in module {module!r}")

    def call(self, module, qualname, args, kwargs, seed, timeout_s):
        fn = self.functions[(module, qualname)]
        self.calls += 1
        self.history.append((copy.deepcopy(args), copy.deepcopy(kwargs), seed))
        if self.io_pred is not None and self.io_pred(args, kwargs):
            return Observation(kind="io", io_event="open")
        if self.timeout_pred is not None and self.timeout_pred(args, kwargs):
            return Observation(kind="timeout")
        args = copy.deepcopy(args)
        kwargs = copy.deepcopy(kwargs)
        random.seed(seed)
        started = time.perf_counter()
        try:
            value = fn(*args, **kwargs)
            obs = Observation(kind="return", value_nf=nf(value), value_repr=_cap(repr(value)))
        except KeyboardInterrupt:
            raise
        except BaseException as exc:
            obs = Observation(kind="raise",
                              exc_type=f"{type(exc).__module__}.{type(exc).__qualname__}",
                              exc_msg=str(exc)[:500])
        mutated = (args, kwargs)
        return dataclasses.replace(
            obs, mutated_nf=nf(mutated), mutated_repr=_cap(repr(mutated)),
            duration_ms=(time.perf_counter() - started) * 1000.0)

    def cov_start(self, module):
        self.cov_modules.append(module)

    def cov_stop(self, module, span):
        ran = module in self.cov_modules
        return FakeCovStats(branch_pct=100.0 if ran else 0.0,
                            arcs_total=2, arcs_hit=2 if ran else 0, unreached=())


def make_pair(old_src, new_src, qualname, *, path="fx.py", old_path=None):
    old_path = path if old_path is None else old_path
    return FunctionPair(
        id=f"{path}::{qualname}", path=path, old_path=old_path, qualname=qualname,
        old_src=old_src, new_src=new_src,
        old_span=Span(1, old_src.count("\n") + 1), new_span=Span(1, new_src.count("\n") + 1),
        status="modified", signature_compat="same", callable_kind="function", complexity=1)


def cfg(**overrides):
    defaults = dict(max_examples=200, self_check_inputs=25, timeout_s=2.0,
                    time_budget_s=120.0, shrink_cap_s=15.0, min_inputs=100)
    defaults.update(overrides)
    return Config(**defaults)


PURITY = PurityReport()


def slug_old(s):
    return "-".join(s.lower().split())


def slug_new(s):
    return "-".join(s.lower().split(" "))


def slug_pair():
    old_src = "def slugify(s: str) -> str:\n    return '-'.join(s.lower().split())\n"
    new_src = "def slugify(s: str) -> str:\n    return '-'.join(s.lower().split(' '))\n"
    return make_pair(old_src, new_src, "slugify")


def slug_plan():
    pair = slug_pair()
    return build_plan(pair, {"s": "st.text(alphabet='ab -', max_size=12)"})


def run_slugify(seed=1729, old_fn=slug_old, new_fn=slug_new, old2_fn=slug_old, **cfg_over):
    pair = slug_pair()
    plan = slug_plan()
    workers = (FakeWorker({(MODULE, "slugify"): old_fn}),
               FakeWorker({(MODULE, "slugify"): new_fn}),
               FakeWorker({(MODULE, "slugify"): old2_fn}))
    return run_function(pair, plan, *workers, cfg(**cfg_over), seed, PURITY)


def test_slugify_divergence_shrunk(capsys):
    result = run_slugify()
    out = capsys.readouterr().out
    assert out == ""
    assert result.verdict == Verdict.DIVERGENCE, result.detail
    assert result.reason is None
    assert result.divergence is not None
    assert result.divergence.field == "value"
    assert result.divergence.shrunk is True
    (args_repr, kwargs_repr) = (result.divergence.args_repr, result.divergence.kwargs_repr)
    assert kwargs_repr == {}
    assert len(args_repr) == 1
    assert len(args_repr[0]) <= 4
    assert result.divergence.args_encoded is not None
    from seam_diff.codec import decode
    decoded_args, decoded_kwargs = decode(result.divergence.args_encoded)
    assert decoded_kwargs == {}
    assert len(decoded_args) == 1
    assert repr(decoded_args[0]) == result.divergence.args_repr[0]
    assert result.repro == "seam repro --receipt receipt.json --fn fx.py::slugify"
    assert result.coverage is not None and result.coverage.old_branch_pct is not None
    assert result.inputs_run >= 1
    print("shrunk slugify args_repr:", args_repr)


def test_draw_time_strategy_error_is_clean_no_strategy():
    old_src = "def f(x: str) -> str:\n    return x\n"
    pair = make_pair(old_src, old_src, "f")
    plan = build_plan(pair, {"x": "st.just('a').map(lambda s: s * 10001)"})
    assert isinstance(plan, StrategyPlan), plan
    fn = lambda x: x
    workers = (FakeWorker({(MODULE, "f"): fn}), FakeWorker({(MODULE, "f"): fn}),
               FakeWorker({(MODULE, "f"): fn}))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.NO_STRATEGY
    assert "StrategyError" in (result.detail or "")
    assert result.inputs_run == 0


def test_identical_pair_no_divergence():
    def add(a, b):
        return a + b

    old_src = "def add(a: int, b: int) -> int:\n    return a + b\n"
    pair = make_pair(old_src, old_src, "add")
    plan = build_plan(pair, {})
    workers = (FakeWorker({(MODULE, "add"): add}),
               FakeWorker({(MODULE, "add"): add}),
               FakeWorker({(MODULE, "add"): add}))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.NO_DIVERGENCE_FOUND
    assert result.divergence is None
    assert result.reason is None
    assert result.inputs_run >= 100
    assert result.inputs_rejected == 0
    assert result.coverage is not None
    assert result.coverage.old_branch_pct is not None
    assert result.coverage.new_branch_pct is not None


def test_old2_differing_gives_nondeterministic():
    def add(a, b):
        return a + b

    def shifted(a, b):
        return a + b + 1

    old_src = "def add(a: int, b: int) -> int:\n    return a + b\n"
    pair = make_pair(old_src, old_src, "add")
    plan = build_plan(pair, {})
    workers = (FakeWorker({(MODULE, "add"): add}),
               FakeWorker({(MODULE, "add"): add}),
               FakeWorker({(MODULE, "add"): shifted}))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.NONDETERMINISTIC
    assert result.detail


def test_io_observation_in_self_check():
    def add(a, b):
        return a + b

    old_src = "def add(a: int, b: int) -> int:\n    return a + b\n"
    pair = make_pair(old_src, old_src, "add")
    plan = build_plan(pair, {})
    workers = (FakeWorker({(MODULE, "add"): add}, io_pred=lambda a, k: True),
               FakeWorker({(MODULE, "add"): add}),
               FakeWorker({(MODULE, "add"): add}))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.IO_OBSERVED
    assert "open" in (result.detail or "")


def test_io_observation_in_differential():
    def add(a, b):
        return a + b

    old_src = "def add(a: int, b: int) -> int:\n    return a + b\n"
    pair = make_pair(old_src, old_src, "add")
    plan = build_plan(pair, {})
    # the new worker is not called during the self-check, so io after its first
    # differential call lands in the differential loop, not the self-check
    new_worker = FakeWorker({(MODULE, "add"): add})
    new_worker.io_pred = lambda a, k: new_worker.calls > 1
    workers = (FakeWorker({(MODULE, "add"): add}), new_worker,
               FakeWorker({(MODULE, "add"): add}))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.IO_OBSERVED
    assert "open" in (result.detail or "")
    assert result.coverage is not None


def test_new_timeout_on_negative_gives_kind_divergence():
    def clamp(n):
        return max(n, 0)

    old_src = "def clamp(n: int) -> int:\n    return max(n, 0)\n"
    pair = make_pair(old_src, old_src, "clamp")
    plan = build_plan(pair, {})
    workers = (FakeWorker({(MODULE, "clamp"): clamp}),
               FakeWorker({(MODULE, "clamp"): clamp}, timeout_pred=lambda a, k: a[0] < 0),
               FakeWorker({(MODULE, "clamp"): clamp}))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.DIVERGENCE
    assert result.divergence.field == "kind"
    assert result.divergence.shrunk is True
    assert result.divergence.args_repr[0] in ("-1", "-2")


def test_both_timeout_everywhere_gives_insufficient_inputs():
    def slow(n):
        return n

    old_src = "def slow(n: int) -> int:\n    return n\n"
    pair = make_pair(old_src, old_src, "slow")
    plan = build_plan(pair, {})
    workers = (FakeWorker({(MODULE, "slow"): slow}, timeout_pred=lambda a, k: True),
               FakeWorker({(MODULE, "slow"): slow}, timeout_pred=lambda a, k: True),
               FakeWorker({(MODULE, "slow"): slow}, timeout_pred=lambda a, k: True))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.INSUFFICIENT_INPUTS
    assert result.inputs_run == 0
    assert result.inconclusive > 0


def test_import_failure_gives_unverifiable():
    old_src = "def add(a: int, b: int) -> int:\n    return a + b\n"
    pair = make_pair(old_src, old_src, "add")
    plan = build_plan(pair, {})

    def add(a, b):
        return a + b

    workers = (FakeWorker({(MODULE, "add"): add}),
               FakeWorker({}, ),
               FakeWorker({(MODULE, "add"): add}))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.IMPORT_FAILED
    assert "new" in (result.detail or "")


def strip_time(result):
    def strip_obs(obs):
        return dataclasses.replace(obs, duration_ms=0.0)

    divergence = result.divergence
    if divergence is not None:
        divergence = dataclasses.replace(divergence, old=strip_obs(divergence.old),
                                         new=strip_obs(divergence.new))
    return dataclasses.replace(result, elapsed_s=0.0, divergence=divergence)


def test_same_seed_gives_same_result():
    first = run_slugify(seed=1729)
    second = run_slugify(seed=1729)
    assert strip_time(first) == strip_time(second)


def test_shrink_cap_marks_divergence_not_shrunk():
    uncapped = run_slugify()
    capped = run_slugify(shrink_cap_s=0.0)
    assert capped.verdict == Verdict.DIVERGENCE
    assert capped.divergence is not None
    assert capped.divergence.field == "value"
    assert capped.divergence.shrunk is False
    assert uncapped.divergence.shrunk is True
    assert len("".join(capped.divergence.args_repr)) >= len("".join(uncapped.divergence.args_repr))


def test_same_seed_gives_same_result_without_divergence():
    def add(a, b):
        return a + b

    old_src = "def add(a: int, b: int) -> int:\n    return a + b\n"
    pair = make_pair(old_src, old_src, "add")
    plan = build_plan(pair, {})
    workers = (FakeWorker({(MODULE, "add"): add}),
               FakeWorker({(MODULE, "add"): add}),
               FakeWorker({(MODULE, "add"): add}))
    first = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    second = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert strip_time(first) == strip_time(second)


def test_both_raise_same_type_counts_rejected():
    def broken(a, b):
        raise ValueError("nope")

    old_src = "def broken(a: int, b: int) -> int:\n    raise ValueError('nope')\n"
    pair = make_pair(old_src, old_src, "broken")
    plan = build_plan(pair, {})
    workers = tuple(FakeWorker({(MODULE, "broken"): broken}) for _ in range(3))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.INSUFFICIENT_INPUTS
    assert result.inputs_rejected == result.inputs_run
    assert result.inputs_run > 0


def test_moved_pair_loads_and_covers_old_and_new_modules():
    old_src = "def f(x: int) -> int:\n    return 0\n"
    new_src = "def f(x: int) -> int:\n    return 1\n"
    pair = make_pair(old_src, new_src, "f", path="pkg/newmod.py", old_path="pkg/oldmod.py")
    plan = build_plan(pair, {"x": "st.integers(0, 3)"})
    old_worker = FakeWorker({("pkg.oldmod", "f"): lambda x: 0})
    new_worker = FakeWorker({("pkg.newmod", "f"): lambda x: 1})
    old2_worker = FakeWorker({("pkg.oldmod", "f"): lambda x: 0})
    result = run_function(pair, plan, old_worker, new_worker, old2_worker, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.DIVERGENCE, result.detail
    assert old_worker.cov_modules == ["pkg.oldmod"]
    assert new_worker.cov_modules == ["pkg.newmod"]
    assert old2_worker.calls > 0


def test_time_budget_does_not_interrupt_shrink():
    old_src = "def f(s: str) -> str:\n    return s\n"
    new_src = "def f(s: str) -> str:\n    return s + 'x'\n"
    pair = make_pair(old_src, new_src, "f")
    plan = build_plan(pair, {"s": "st.text(alphabet='ab', min_size=1, max_size=4)"})

    def slow_new(s):
        time.sleep(0.08)
        return s + "x"

    workers = (FakeWorker({(MODULE, "f"): lambda s: s}),
               FakeWorker({(MODULE, "f"): slow_new}),
               FakeWorker({(MODULE, "f"): lambda s: s}))
    result = run_function(pair, plan, *workers,
                          cfg(time_budget_s=0.05, shrink_cap_s=15.0, timeout_s=2.0),
                          1729, PURITY)
    assert result.verdict == Verdict.DIVERGENCE, result.detail
    assert result.divergence is not None
    assert result.divergence.shrunk is True


def test_shrink_cap_stops_worker_calls_after_first_failure():
    pair = slug_pair()
    plan = slug_plan()
    old_worker = FakeWorker({(MODULE, "slugify"): slug_old})
    new_worker = FakeWorker({(MODULE, "slugify"): slug_new})
    old2_worker = FakeWorker({(MODULE, "slugify"): slug_old})
    result = run_function(pair, plan, old_worker, new_worker, old2_worker,
                          cfg(shrink_cap_s=0.0), 1729, PURITY)
    assert result.verdict == Verdict.DIVERGENCE, result.detail
    assert result.divergence is not None
    assert result.divergence.shrunk is False
    calls = new_worker.history
    assert calls
    failing = [i for i, (args, kwargs, seed) in enumerate(calls)
               if slug_old(*args, **kwargs) != slug_new(*args, **kwargs)]
    assert failing
    assert failing[0] == len(calls) - 1


def test_io_during_shrink_is_io_observed():
    old_src = "def f(n: int) -> int:\n    return 0\n"
    new_src = "def f(n: int) -> int:\n    return 1\n"
    pair = make_pair(old_src, new_src, "f")
    plan = build_plan(pair, {"n": "st.integers(1, 10)"})

    def old_fn(n):
        return n if n == 1 else 0

    def new_fn(n):
        return n if n == 1 else 1

    new_worker = FakeWorker({(MODULE, "f"): new_fn})
    new_worker.io_pred = lambda a, k: new_worker.calls >= 3
    workers = (FakeWorker({(MODULE, "f"): old_fn}), new_worker,
               FakeWorker({(MODULE, "f"): old_fn}))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.IO_OBSERVED
    assert "open" in (result.detail or "")
    assert result.coverage is not None
    assert new_worker.calls >= 3


def test_inconclusive_counts_only_generate_phase():
    old_src = "def f(n: int) -> int:\n    return 0\n"
    new_src = "def f(n: int) -> int:\n    return 1\n"
    pair = make_pair(old_src, new_src, "f")
    plan = build_plan(pair, {"n": "st.integers(1, 3)"})

    def old_fn(n):
        return 0

    def new_fn(n):
        return 1 if n >= 3 else 0

    old_worker = FakeWorker({(MODULE, "f"): old_fn},
                            timeout_pred=lambda a, k: a[0] == 2)
    new_worker = FakeWorker({(MODULE, "f"): new_fn},
                            timeout_pred=lambda a, k: a[0] == 2)
    old2_worker = FakeWorker({(MODULE, "f"): old_fn},
                             timeout_pred=lambda a, k: a[0] == 2)
    result = run_function(pair, plan, old_worker, new_worker, old2_worker,
                          cfg(max_examples=50), 1729, PURITY)
    assert result.verdict == Verdict.DIVERGENCE, result.detail
    args_seq = [args for args, kwargs, seed in new_worker.history]
    first_fail = next(i for i, args in enumerate(args_seq) if args[0] >= 3)
    timeout_indices = [i for i, args in enumerate(args_seq) if args[0] == 2]
    assert any(i > first_fail for i in timeout_indices)
    assert result.inconclusive == sum(1 for i in timeout_indices if i < first_fail)


def test_unsatisfiable_self_check_is_no_strategy_not_crash():
    old_src = "def f(x: int) -> int:\n    return x\n"
    pair = make_pair(old_src, old_src, "f")
    plan = build_plan(pair, {"x": "st.integers().filter(lambda x: False)"})
    assert isinstance(plan, StrategyPlan), getattr(plan, "detail", None)
    workers = tuple(FakeWorker({(MODULE, "f"): lambda x: x}) for _ in range(3))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.NO_STRATEGY
    assert "Unsatisfiable" in (result.detail or "")


def test_filter_work_budget_self_check_is_no_strategy_not_nondeterministic():
    old_src = "def f(x: int) -> int:\n    return x\n"
    pair = make_pair(old_src, old_src, "f")
    plan = build_plan(
        pair,
        {"x": "st.integers().filter(lambda x: len([0 for _ in range(10000)]) < 0)"},
    )
    assert isinstance(plan, StrategyPlan), getattr(plan, "detail", None)
    workers = tuple(FakeWorker({(MODULE, "f"): lambda x: x}) for _ in range(3))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.NO_STRATEGY
    assert result.reason != Reason.NONDETERMINISTIC
    assert "Unsatisfiable filter" in (result.detail or "")


def test_invalid_argument_self_check_is_no_strategy_not_crash():
    old_src = "def f(x: int) -> int:\n    return x\n"
    pair = make_pair(old_src, old_src, "f")
    plan = build_plan(pair, {"x": "st.integers(min_value=5, max_value=1)"})
    assert isinstance(plan, StrategyPlan), getattr(plan, "detail", None)
    workers = tuple(FakeWorker({(MODULE, "f"): lambda x: x}) for _ in range(3))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.NO_STRATEGY
    assert "InvalidArgument" in (result.detail or "")


def test_differential_unsatisfiable_after_some_inputs_is_insufficient_inputs():
    from hypothesis import strategies as st
    from hypothesis.errors import Unsatisfiable

    old_src = "def f(x: int) -> int:\n    return x\n"
    pair = make_pair(old_src, old_src, "f")
    plan = build_plan(pair, {"x": "st.integers(0, 5)"})
    assert isinstance(plan, StrategyPlan)
    original_builder = plan._builder
    build_count = {"n": 0}

    def wrapped_builder():
        build_count["n"] += 1
        base = original_builder()
        if build_count["n"] == 1:
            return base
        draw_count = {"n": 0}

        def fail_after(ca):
            draw_count["n"] += 1
            if draw_count["n"] >= 2:
                raise Unsatisfiable("no more examples")
            return ca

        return base.map(fail_after)

    object.__setattr__(plan, "_builder", wrapped_builder)
    workers = tuple(FakeWorker({(MODULE, "f"): lambda x: x}) for _ in range(3))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.INSUFFICIENT_INPUTS
    assert "Unsatisfiable" in (result.detail or "")
    assert result.inputs_run == 1


def test_call_seed_is_deterministic_and_input_keyed():
    from seam_diff.differential import call_seed

    assert call_seed(1729, (1,), {}) == call_seed(1729, (1,), {})
    assert call_seed(1729, (1,), {}) != call_seed(1730, (1,), {})
    assert call_seed(1729, (1,), {}) != call_seed(1729, (2,), {})
    assert call_seed(1729, (), {"a": 1, "b": 2}) == call_seed(1729, (), {"b": 2, "a": 1})
    assert call_seed(1729, (1,), {}) != call_seed(1729, (1,), {"a": 1})


def test_replayed_inputs_use_one_seed():
    from seam_diff.differential import call_seed

    old_src = "def f(x: int) -> int:\n    return x\n"
    new_src = "def f(x: int) -> int:\n    return x + 1\n"
    pair = make_pair(old_src, new_src, "f")
    plan = build_plan(pair, {"x": "st.integers(0, 3)"})
    old_worker = FakeWorker({(MODULE, "f"): lambda x: x})
    new_worker = FakeWorker({(MODULE, "f"): lambda x: x + 1})
    old2_worker = FakeWorker({(MODULE, "f"): lambda x: x})
    result = run_function(pair, plan, old_worker, new_worker, old2_worker, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.DIVERGENCE
    assert new_worker.history
    seeds_by_input: dict[tuple, list[int]] = {}
    for args, kwargs, seed in new_worker.history:
        assert seed == call_seed(1729, args, kwargs)
        key = (args, tuple(sorted(kwargs.items())))
        seeds_by_input.setdefault(key, []).append(seed)
    assert all(len(set(seeds)) == 1 for seeds in seeds_by_input.values())


def test_settings_kwargs_isolated_from_loaded_profile():
    from hypothesis import Phase, settings
    from seam_diff.differential import _settings_kwargs

    settings.register_profile("seam_leak_test", derandomize=True, print_blob=True,
                              report_multiple_bugs=True, stateful_step_count=1,
                              database=None, deadline=1)
    settings.load_profile("seam_leak_test")
    try:
        resolved = settings(**_settings_kwargs(10, [Phase.generate]))
        assert resolved.derandomize is False
        assert resolved.print_blob is False
        assert resolved.report_multiple_bugs is False
        assert resolved.stateful_step_count == 50
        assert resolved.max_examples == 10
        assert resolved.database is None
        assert resolved.deadline is None
    finally:
        settings.load_profile("default")


def test_new_that_diverges_once_is_nondeterministic_not_divergence():
    seen = {"calls": 0}

    def new_once(s):
        seen["calls"] += 1
        return "first-call-only" if seen["calls"] == 1 else slug_old(s)

    result = run_slugify(new_fn=new_once)
    assert result.verdict == Verdict.UNVERIFIABLE, result.divergence
    assert result.reason == Reason.NONDETERMINISTIC


def _history_plan(pair, builders):
    from seam_diff.strategy import Strategy

    plan = StrategyPlan(info=Strategy(source="override", expr="history"))
    calls = {"n": 0}

    def build():
        calls["n"] += 1
        return builders[calls["n"] - 1]()

    object.__setattr__(plan, "_builder", build)
    return plan


def _flaky_draw_strategy():
    from hypothesis import strategies as st
    from seam_diff.strategy import CallArgs

    draws = {"n": 0}

    def bump(x):
        draws["n"] += 1
        if draws["n"] == 1:
            raise RuntimeError("history-dependent draw")
        return CallArgs((x,), {})

    return st.integers(0, 5).map(bump)


def test_history_dependent_strategy_self_check_is_no_strategy():
    old_src = "def f(x: int) -> int:\n    return 42\n"
    pair = make_pair(old_src, old_src, "f")
    plan = _history_plan(pair, [_flaky_draw_strategy])
    fn = lambda x: 42
    workers = tuple(FakeWorker({(MODULE, "f"): fn}) for _ in range(3))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.NO_STRATEGY
    assert result.reason != Reason.NONDETERMINISTIC
    assert "Hypothesis Flaky" in (result.detail or "")
    assert result.inputs_run == 0


def test_history_dependent_strategy_differential_is_no_strategy():
    from hypothesis import strategies as st
    from seam_diff.strategy import CallArgs

    old_src = "def f(x: int) -> int:\n    return 42\n"
    pair = make_pair(old_src, old_src, "f")
    clean = lambda: st.integers(0, 5).map(lambda x: CallArgs((x,), {}))
    plan = _history_plan(pair, [clean, _flaky_draw_strategy])
    fn = lambda x: 42
    workers = tuple(FakeWorker({(MODULE, "f"): fn}) for _ in range(3))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.NO_STRATEGY
    assert result.reason != Reason.NONDETERMINISTIC
    assert "Hypothesis Flaky" in (result.detail or "")


class _UnseededWorker(FakeWorker):
    def call(self, module, qualname, args, kwargs, seed, timeout_s):
        fn = self.functions[(module, qualname)]
        self.calls += 1
        self.history.append((copy.deepcopy(args), copy.deepcopy(kwargs), seed))
        args = copy.deepcopy(args)
        kwargs = copy.deepcopy(kwargs)
        started = time.perf_counter()
        try:
            value = fn(*args, **kwargs)
            obs = Observation(kind="return", value_nf=nf(value), value_repr=_cap(repr(value)))
        except BaseException as exc:
            obs = Observation(kind="raise",
                              exc_type=f"{type(exc).__module__}.{type(exc).__qualname__}",
                              exc_msg=str(exc)[:500])
        mutated = (args, kwargs)
        return dataclasses.replace(
            obs, mutated_nf=nf(mutated), mutated_repr=_cap(repr(mutated)),
            duration_ms=(time.perf_counter() - started) * 1000.0)


def test_random_random_function_is_nondeterministic():
    def f(x):
        return random.random()

    old_src = "def f(x: int) -> float:\n    return random.random()\n"
    pair = make_pair(old_src, old_src, "f")
    plan = build_plan(pair, {"x": "st.integers(0, 3)"})
    workers = tuple(_UnseededWorker({(MODULE, "f"): f}) for _ in range(3))
    result = run_function(pair, plan, *workers, cfg(), 1729, PURITY)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.NONDETERMINISTIC


@dataclass(frozen=True)
class FakeProfileStats:
    kind: str = "return"
    peak_mem_bytes: int = 10000
    current_mem_bytes: int = 1000
    cpu_median_us: float = 100.0
    cpu_min_us: float = 90.0
    cpu_max_us: float = 110.0
    cpu_iqr_us: float = 10.0
    repeats_run: int = 3
    clock: str = "perf_counter"
    io_event: str | None = None
    exc_type: str | None = None


class ProfileFakeWorker(FakeWorker):
    def __init__(self, functions, *, profile_fn=None, **kwargs):
        super().__init__(functions, **kwargs)
        self.profile_fn = profile_fn or (
            lambda module, qualname, args, kwargs: FakeProfileStats())
        self.profile_calls = []
        self.events = []

    def profile(self, module, qualname, args, kwargs, seed, timeout_s, *,
                repeats=5, budget_s=None):
        self.events.append(("profile", module))
        self.profile_calls.append((module, qualname, copy.deepcopy(args),
                                   copy.deepcopy(kwargs), seed, timeout_s,
                                   repeats, budget_s))
        return self.profile_fn(module, qualname, args, kwargs)

    def cov_stop(self, module, span):
        self.events.append(("cov_stop", module))
        return super().cov_stop(module, span)


def profile_cfg(**overrides):
    defaults = dict(max_examples=80, self_check_inputs=15, min_inputs=20,
                    timeout_s=2.0, time_budget_s=120.0, shrink_cap_s=15.0)
    defaults.update(overrides)
    return cfg(**defaults)


def test_profile_runs_only_on_no_divergence_found():
    old_src = "def f(xs: list) -> int:\n    return len(xs)\n"

    def f(xs):
        return len(xs)

    pair = make_pair(old_src, old_src, "f")
    plan = build_plan(pair, {"xs": "st.lists(st.integers(0, 5), max_size=8)"})

    def profile_fn(module, qualname, args, kwargs):
        n = len(args[0])
        return FakeProfileStats(peak_mem_bytes=100 + 2 * n, cpu_median_us=10.0 * n)

    workers = tuple(ProfileFakeWorker({(MODULE, "f"): f}, profile_fn=profile_fn)
                    for _ in range(3))
    result = run_function(pair, plan, *workers, profile_cfg(), 1729, PURITY)
    assert result.verdict == Verdict.NO_DIVERGENCE_FOUND, result.detail
    assert result.resources is not None
    assert result.resources.samples_profiled > 0
    assert result.resources.scaling is not None
    assert result.resources.scaling.param == "xs"
    assert result.resources.scaling.sizes == (32, 64, 128, 256, 512, 1024)
    assert workers[0].profile_calls and workers[1].profile_calls
    assert workers[2].profile_calls == []
    module, qualname, args, kwargs, seed, timeout_s, repeats, budget_s = workers[0].profile_calls[0]
    assert module == MODULE and qualname == "f"
    assert timeout_s == pytest.approx(2.0)
    assert budget_s == pytest.approx(0.5)

    divergent_pair = slug_pair()
    divergent_plan = slug_plan()
    divergent_workers = (
        ProfileFakeWorker({(MODULE, "slugify"): slug_old}),
        ProfileFakeWorker({(MODULE, "slugify"): slug_new}),
        ProfileFakeWorker({(MODULE, "slugify"): slug_old}),
    )
    divergent = run_function(divergent_pair, divergent_plan, *divergent_workers,
                             profile_cfg(), 1729, PURITY)
    assert divergent.verdict == Verdict.DIVERGENCE
    assert divergent.resources is None
    assert all(w.profile_calls == [] for w in divergent_workers)

    broken_src = "def broken(a: int, b: int) -> int:\n    raise ValueError('nope')\n"

    def broken(a, b):
        raise ValueError("nope")

    broken_pair = make_pair(broken_src, broken_src, "broken")
    broken_plan = build_plan(broken_pair, {"a": "st.integers(0, 5)", "b": "st.integers(0, 5)"})
    broken_workers = tuple(ProfileFakeWorker({(MODULE, "broken"): broken}) for _ in range(3))
    unverifiable = run_function(broken_pair, broken_plan, *broken_workers,
                                profile_cfg(), 1729, PURITY)
    assert unverifiable.verdict == Verdict.UNVERIFIABLE
    assert unverifiable.resources is None
    assert all(w.profile_calls == [] for w in broken_workers)


def test_legacy_worker_without_profile_gives_no_resources():
    def add(a, b):
        return a + b

    old_src = "def add(a: int, b: int) -> int:\n    return a + b\n"
    pair = make_pair(old_src, old_src, "add")
    plan = build_plan(pair, {"a": "st.integers(0, 5)", "b": "st.integers(0, 5)"})
    workers = tuple(FakeWorker({(MODULE, "add"): add}) for _ in range(3))
    assert not any(callable(getattr(w, "profile", None)) for w in workers)
    result = run_function(pair, plan, *workers, profile_cfg(), 1729, PURITY)
    assert result.verdict == Verdict.NO_DIVERGENCE_FOUND
    assert result.resources is None
    assert result.divergence is None


def test_profile_failures_never_change_behavioral_verdict():
    def add(a, b):
        return a + b

    old_src = "def add(a: int, b: int) -> int:\n    return a + b\n"
    pair = make_pair(old_src, old_src, "add")
    plan = build_plan(pair, {"a": "st.integers(0, 5)", "b": "st.integers(0, 5)"})

    def raising(module, qualname, args, kwargs):
        raise RuntimeError("profile failed")

    profile_fns = [raising]
    for kind in ("io", "timeout", "crash", "raise"):
        profile_fns.append(
            lambda module, qualname, args, kwargs, kind=kind: FakeProfileStats(kind=kind))

    for profile_fn in profile_fns:
        workers = tuple(ProfileFakeWorker({(MODULE, "add"): add}, profile_fn=profile_fn)
                        for _ in range(3))
        result = run_function(pair, plan, *workers, profile_cfg(), 1729, PURITY)
        assert result.verdict == Verdict.NO_DIVERGENCE_FOUND, result.detail
        assert result.reason is None
        assert result.divergence is None
        assert result.resources is None
        assert result.inputs_run >= 20

    calls = {"n": 0}

    def flaky(module, qualname, args, kwargs):
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("later failure")
        return FakeProfileStats()

    workers = tuple(ProfileFakeWorker({(MODULE, "add"): add}, profile_fn=flaky)
                    for _ in range(3))
    result = run_function(pair, plan, *workers, profile_cfg(), 1729, PURITY)
    assert result.verdict == Verdict.NO_DIVERGENCE_FOUND
    assert result.divergence is None


def test_profile_disabled_in_differential():
    def add(a, b):
        return a + b

    old_src = "def add(a: int, b: int) -> int:\n    return a + b\n"
    pair = make_pair(old_src, old_src, "add")
    plan = build_plan(pair, {"a": "st.integers(0, 5)", "b": "st.integers(0, 5)"})
    workers = tuple(ProfileFakeWorker({(MODULE, "add"): add}) for _ in range(3))
    result = run_function(pair, plan, *workers, profile_cfg(profile_resources=False),
                          1729, PURITY)
    assert result.verdict == Verdict.NO_DIVERGENCE_FOUND
    assert result.resources is None
    assert all(w.profile_calls == [] for w in workers)


def test_profiling_runs_after_coverage_stops_and_attaches_regression():
    def identity(n):
        return n

    old_src = "def f(n: int) -> int:\n    return n\n"
    pair = make_pair(old_src, old_src, "f")
    plan = build_plan(pair, {"n": "st.integers(0, 1000)"})

    def old_profile(module, qualname, args, kwargs):
        return FakeProfileStats(peak_mem_bytes=100_000, cpu_median_us=100.0,
                                cpu_iqr_us=5.0)

    def new_profile(module, qualname, args, kwargs):
        return FakeProfileStats(peak_mem_bytes=1_000_000, cpu_median_us=600.0,
                                cpu_iqr_us=25.0)

    old_worker = ProfileFakeWorker({(MODULE, "f"): identity}, profile_fn=old_profile)
    new_worker = ProfileFakeWorker({(MODULE, "f"): identity}, profile_fn=new_profile)
    old2_worker = ProfileFakeWorker({(MODULE, "f"): identity}, profile_fn=old_profile)
    result = run_function(pair, plan, old_worker, new_worker, old2_worker,
                          profile_cfg(), 1729, PURITY)
    assert result.verdict == Verdict.NO_DIVERGENCE_FOUND, result.detail
    resources = result.resources
    assert resources is not None
    assert resources.mem_regression is True
    assert resources.cpu_regression is True
    assert resources.has_regression is True
    assert resources.old_peak_mem_bytes == 100_000
    assert resources.new_peak_mem_bytes == 1_000_000
    assert resources.old_cpu_iqr_us == pytest.approx(5.0)
    assert resources.new_cpu_iqr_us == pytest.approx(25.0)
    assert resources.note is not None
    assert "not a complexity proof" in resources.note
    assert old2_worker.profile_calls == []
    for worker in (old_worker, new_worker):
        first_profile = next(i for i, e in enumerate(worker.events) if e[0] == "profile")
        last_cov_stop = max(i for i, e in enumerate(worker.events) if e[0] == "cov_stop")
        assert last_cov_stop < first_profile

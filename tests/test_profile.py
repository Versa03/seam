"""Deterministic differential resource profiler tests. See docs/CONTRACTS.md 15.2."""
from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass

import pytest

from seam_diff.model import Config, FunctionPair, Span
from seam_diff.profile import (
    COLLECTION_SIZES,
    INT_SIZES,
    TopKSampler,
    _MAX_SCALING_OPCODES,
    fit_complexity_class,
    input_size,
    parameter_names,
    profile_function,
    scale_value,
    select_scalable_param,
)

BANNED = re.compile("|".join(["equiv" + "alent", "prov" + "en", "veri" + "fied",
                               "guaran" + "teed"]), re.IGNORECASE)


@dataclass(frozen=True)
class FakeStats:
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
    opcodes: int | None = None


@dataclass(frozen=True)
class LegacyStats:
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


class ProfilingWorker:
    def __init__(self, profile_fn):
        self.profile_fn = profile_fn
        self.calls: list[dict] = []

    def profile(self, module, qualname, args, kwargs, seed, timeout_s, *,
                repeats=5, budget_s=None):
        self.calls.append({
            "module": module,
            "qualname": qualname,
            "args": copy.deepcopy(args),
            "kwargs": copy.deepcopy(kwargs),
            "seed": seed,
            "timeout_s": timeout_s,
            "repeats": repeats,
            "budget_s": budget_s,
        })
        return self.profile_fn(module, qualname, args, kwargs)


def make_pair(old_src, new_src=None, qualname="f", *, path="fx.py", old_path=None):
    if new_src is None:
        new_src = old_src
    if old_path is None:
        old_path = path
    old_span = Span(1, old_src.count("\n") + 1) if old_src is not None else None
    new_span = Span(1, new_src.count("\n") + 1) if new_src is not None else None
    return FunctionPair(
        id=f"{path}::{qualname}", path=path, old_path=old_path, qualname=qualname,
        old_src=old_src, new_src=new_src, old_span=old_span, new_span=new_span,
        status="modified", signature_compat="same", callable_kind="function", complexity=1,
    )


def cfg(**overrides):
    defaults = dict(profile_resources=True, profile_budget_s=3.0, timeout_s=2.0,
                    mem_regression_ratio=3.0, cpu_regression_ratio=5.0,
                    min_mem_delta_bytes=65536, min_cpu_us=500.0)
    defaults.update(overrides)
    return Config(**defaults)


def test_input_size_is_structural_and_bounded():
    assert input_size((), {}) == 2
    assert input_size(("abc",), {}) == 1 + 3 + 1
    assert input_size((), {"x": b"ab"}) == 1 + 1 + 1 + 2
    assert input_size((7,), {}) == 1 + 3 + 1
    assert input_size((True,), {}) == 1 + 1 + 1
    assert input_size(({"a": 1},), {}) == 1 + (1 + 1 + 1) + 1
    assert input_size(([1, 2, 3],), {}) == 8

    nested = []
    for _ in range(100):
        nested = [nested]
    depth_size = input_size((nested,), {})
    assert 0 < depth_size < 100

    big = [1 << 100] * 10000
    node_size = input_size((big,), {})
    assert 400_000 < node_size < 600_000

    cyclic = []
    cyclic.append(cyclic)
    assert input_size((cyclic,), {}) > 0


def test_topk_sampler_keeps_largest_distinct_deterministically():
    sampler = TopKSampler(k=3)
    small = (([1],), {})
    large = ((list(range(10)),), {})
    text = (("abcdef",), {})
    sampler.add(*small)
    sampler.add(*large)
    sampler.add(*small)
    sampler.add(*text)
    sampler.add(({"a": 1, "b": 2, "c": 3},), {})
    samples = sampler.samples()
    assert len(samples) == 3
    sizes = [input_size(a, k) for a, k in samples]
    assert sizes == sorted(sizes, reverse=True)
    keys = [tuple(repr(x) for x in a) for a, _ in samples]
    assert len(set(keys)) == 3

    args = ([5, 6, 7],)
    sampler2 = TopKSampler(k=5)
    sampler2.add(args, {})
    args[0].append(99)
    assert sampler2.samples()[0][0][0] == [5, 6, 7]
    assert sampler2.samples()[0][0] is not args

    a = TopKSampler(k=5)
    b = TopKSampler(k=5)
    inputs = [((1,), {}), ((1, 2, 3), {}), (("aa",), {}), (("bb",), {}),
              (({"x": 1},), {}), (([1, 2],), {})]
    for item_args, item_kwargs in inputs:
        a.add(item_args, item_kwargs)
    for item_args, item_kwargs in reversed(inputs):
        b.add(item_args, item_kwargs)
    assert a.samples() == b.samples()

    tie = TopKSampler(k=2)
    tie.add(("bb",), {})
    tie.add(("aa",), {})
    assert [s[0][0] for s in tie.samples()] == ["aa", "bb"]

    empty = TopKSampler(k=0)
    empty.add((1,), {})
    assert empty.samples() == []


def test_scale_value_handles_supported_types():
    assert scale_value([5, 7], 4) == [5, 6, 7, 8]
    assert scale_value([], 3) == [0, 1, 2]
    assert scale_value((2,), 3) == (2, 3, 4)
    assert scale_value(["abcdefghij"], 2) == ["abcdefgh_0", "abcdefgh_1"]
    assert scale_value(["", ""], 2) == ["item_0", "item_1"]
    assert scale_value([1.5], 3) == [0.0, 1.0, 2.0]
    cycled = scale_value([[1], [2]], 5)
    assert cycled == [[1], [2], [1], [2], [1]]
    assert cycled[0] is not cycled[2]

    assert scale_value([1, 2], 4, distinct=False) == [1, 2, 1, 2]
    assert scale_value((1, 2), 4, distinct=False) == (1, 2, 1, 2)

    set_val = scale_value({1, 2}, 4)
    assert isinstance(set_val, set) and set_val == {1, 2, 3, 4}
    frozen_val = scale_value(frozenset({1, 2}), 4)
    assert isinstance(frozen_val, frozenset) and len(frozen_val) == 4
    assert scale_value({1, 2}, 5, distinct=False) == {1, 2}

    assert scale_value({"a": 10, "b": 20}, 3) == {"k_0": 10, "k_1": 20, "k_2": 10}
    assert scale_value({5: "x"}, 3) == {5: "x", 6: "x", 7: "x"}
    assert scale_value({}, 2) == {"k_0": 0, "k_1": 0}
    assert scale_value({(1, 2): 3}, 3) is None

    assert scale_value("ab", 5) == "ababa"
    assert scale_value("", 3) == "aaa"
    assert scale_value(b"ab", 5) == b"ababa"
    assert scale_value(b"", 3) == b"aaa"
    assert scale_value(7, 64) == 64
    assert scale_value(True, 64) is True


def test_parameter_names_and_scalable_selection():
    pair = make_pair("def f(items: list, n: int) -> int:\n    return n\n")
    assert parameter_names(pair) == ["items", "n"]
    selected = select_scalable_param(pair, [(([1, 2], 3), {})])
    assert selected is not None
    assert selected[0] == "items"
    assert selected[2] == COLLECTION_SIZES == (32, 64, 128, 256, 512, 1024)

    int_pair = make_pair("def f(a: int, b: int) -> int:\n    return b\n")
    selected = select_scalable_param(int_pair, [((-1, 5), {})])
    assert selected is not None and selected[0] == "b"
    assert selected[2] == INT_SIZES == (16, 32, 64, 128, 256)
    selected = select_scalable_param(int_pair, [((0, 5), {})])
    assert selected is not None and selected[0] == "a"

    float_pair = make_pair("def f(x: float) -> float:\n    return x\n")
    assert select_scalable_param(float_pair, [((1.5,), {})]) is None

    length_pair = make_pair("def f(a: list, b: str) -> int:\n    return 0\n")
    selected = select_scalable_param(length_pair, [(([1], "abcdef"), {})])
    assert selected is not None and selected[0] == "b"
    tie_pair = make_pair("def f(a: str, b: list) -> int:\n    return 0\n")
    selected = select_scalable_param(tie_pair, [(("ab", [1, 2]), {})])
    assert selected is not None and selected[0] == "a"

    no_src = make_pair(None, None, "f")
    selected = select_scalable_param(no_src, [(([1, 2],), {})])
    assert selected is not None and selected[0] == "arg0"

    method = make_pair("def method(items):\n    return len(items)\n", qualname="C.method")
    assert parameter_names(method) == ["items"]
    kw_pair = make_pair("def f(a, *, items):\n    return len(items)\n")
    selected = select_scalable_param(kw_pair, [((), {"items": [1, 2]})])
    assert selected is not None and selected[0] == "items"


def test_mem_regression_threshold_and_noise_floor():
    pair = make_pair("def f(x: float) -> float:\n    return x\n")
    samples = [((1.5,), {})]

    def run(old_peak, new_peak, **cfg_over):
        old = ProfilingWorker(lambda m, q, a, k: FakeStats(peak_mem_bytes=old_peak))
        new = ProfilingWorker(lambda m, q, a, k: FakeStats(peak_mem_bytes=new_peak))
        return profile_function(pair, old, new, samples, cfg(**cfg_over), 1729)

    regressed = run(100_000, 400_000)
    assert regressed is not None
    assert regressed.mem_ratio == pytest.approx(4.0)
    assert regressed.mem_regression is True
    assert regressed.has_regression is True
    assert regressed.note is not None
    assert "memory" in regressed.note
    assert "not a complexity proof" in regressed.note
    assert not BANNED.search(regressed.note)

    below_ratio = run(100_000, 250_000)
    assert below_ratio is not None
    assert below_ratio.mem_ratio == pytest.approx(2.5)
    assert below_ratio.mem_regression is False
    assert below_ratio.note is None

    below_floor = run(1000, 10000)
    assert below_floor is not None
    assert below_floor.mem_ratio == pytest.approx(10.0)
    assert below_floor.mem_regression is False
    assert below_floor.note is None

    zero_old = run(0, 100_000)
    assert zero_old is not None
    assert zero_old.mem_ratio is None
    assert zero_old.mem_regression is False


def test_cpu_regression_threshold_and_noise_floor():
    pair = make_pair("def f(x: float) -> float:\n    return x\n")
    samples = [((1.5,), {})]

    def run(old_cpu, new_cpu, old_iqr=10.0, new_iqr=20.0):
        old = ProfilingWorker(
            lambda m, q, a, k: FakeStats(peak_mem_bytes=100_000, cpu_median_us=old_cpu,
                                         cpu_iqr_us=old_iqr))
        new = ProfilingWorker(
            lambda m, q, a, k: FakeStats(peak_mem_bytes=100_000, cpu_median_us=new_cpu,
                                         cpu_iqr_us=new_iqr))
        return profile_function(pair, old, new, samples, cfg(), 1729)

    regressed = run(100.0, 600.0, 12.5, 34.5)
    assert regressed is not None
    assert regressed.cpu_ratio == pytest.approx(6.0)
    assert regressed.cpu_regression is True
    assert regressed.old_cpu_iqr_us == pytest.approx(12.5)
    assert regressed.new_cpu_iqr_us == pytest.approx(34.5)
    assert regressed.note is not None and "CPU" in regressed.note

    below_floor = run(10.0, 400.0)
    assert below_floor is not None
    assert below_floor.cpu_ratio == pytest.approx(40.0)
    assert below_floor.cpu_regression is False
    assert below_floor.note is None

    below_ratio = run(200.0, 800.0)
    assert below_ratio is not None
    assert below_ratio.cpu_ratio == pytest.approx(4.0)
    assert below_ratio.cpu_regression is False

    zero_old = run(0.0, 5000.0)
    assert zero_old is not None
    assert zero_old.cpu_ratio is None
    assert zero_old.cpu_regression is False


def test_aggregation_selects_worst_memory_and_cpu_points_independently():
    pair = make_pair("def f(x: float) -> float:\n    return x\n")
    samples = [((1.0,), {}), ((2.0,), {})]

    def old_fn(m, q, args, kwargs):
        if args[0] == 1.0:
            return FakeStats(peak_mem_bytes=100_000, cpu_median_us=100.0, cpu_iqr_us=1.0)
        return FakeStats(peak_mem_bytes=10_000, cpu_median_us=100.0, cpu_iqr_us=2.0)

    def new_fn(m, q, args, kwargs):
        if args[0] == 1.0:
            return FakeStats(peak_mem_bytes=1_000_000, cpu_median_us=110.0, cpu_iqr_us=3.0)
        return FakeStats(peak_mem_bytes=20_000, cpu_median_us=600.0, cpu_iqr_us=4.0)

    result = profile_function(pair, ProfilingWorker(old_fn), ProfilingWorker(new_fn),
                              samples, cfg(), 1729)
    assert result is not None
    assert result.samples_profiled == 2
    assert result.old_peak_mem_bytes == 100_000
    assert result.new_peak_mem_bytes == 1_000_000
    assert result.mem_ratio == pytest.approx(10.0)
    assert result.mem_regression is True
    assert result.old_cpu_median_us == pytest.approx(100.0)
    assert result.new_cpu_median_us == pytest.approx(600.0)
    assert result.cpu_ratio == pytest.approx(6.0)
    assert result.cpu_regression is True
    assert result.old_cpu_iqr_us == pytest.approx(2.0)
    assert result.new_cpu_iqr_us == pytest.approx(4.0)
    assert result.note is not None
    assert "memory/CPU" in result.note


def test_scaling_linear_vs_quadratic_flags_scaling_regression():
    pair = make_pair("def f(items: list) -> int:\n    return len(items)\n")
    samples = [(([1, 2, 3],), {})]

    def old_fn(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=10 * n, cpu_median_us=10.0 * n)

    def new_fn(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=10 * n, cpu_median_us=(n * n) / 30.0)

    result = profile_function(pair, ProfilingWorker(old_fn), ProfilingWorker(new_fn),
                              samples, cfg(), 1729)
    assert result is not None
    scaling = result.scaling
    assert scaling is not None
    assert scaling.param == "items"
    assert scaling.sizes == COLLECTION_SIZES
    assert [p.size for p in scaling.points] == list(COLLECTION_SIZES)
    assert scaling.old_cpu_growth == pytest.approx(4.0)
    assert scaling.new_cpu_growth == pytest.approx(16.0)
    assert scaling.old_mem_growth == pytest.approx(4.0)
    assert scaling.new_mem_growth == pytest.approx(4.0)
    assert scaling.scaling_regression is True
    assert scaling.fit_metric == "cpu_us"
    assert scaling.old_class == "O(n)"
    assert scaling.new_class == "O(n^2)"
    assert scaling.old_r_squared == pytest.approx(1.0)
    assert scaling.new_r_squared == pytest.approx(1.0)
    assert result.mem_regression is False
    assert result.cpu_regression is False
    assert result.note is not None
    assert "scaling" in result.note
    assert not BANNED.search(result.note)


def test_scaling_linear_vs_linear_has_no_false_positives():
    pair = make_pair("def f(items: list) -> int:\n    return len(items)\n")
    samples = [(([1, 2, 3],), {})]

    def make_fn(factor):
        def fn(m, q, args, kwargs):
            n = len(args[0])
            return FakeStats(peak_mem_bytes=1000 + 10 * n, cpu_median_us=factor * 10.0 * n)
        return fn

    clean = profile_function(pair, ProfilingWorker(make_fn(1.0)), ProfilingWorker(make_fn(1.0)),
                             samples, cfg(), 1729)
    assert clean is not None and clean.scaling is not None
    assert clean.scaling.old_cpu_growth == pytest.approx(4.0)
    assert clean.scaling.new_cpu_growth == pytest.approx(4.0)
    assert clean.scaling.scaling_regression is False
    assert clean.mem_regression is False
    assert clean.cpu_regression is False
    assert clean.has_regression is False
    assert clean.note is None

    slower = profile_function(pair, ProfilingWorker(make_fn(1.0)), ProfilingWorker(make_fn(2.0)),
                              samples, cfg(), 1729)
    assert slower is not None and slower.scaling is not None
    assert slower.scaling.new_cpu_growth == pytest.approx(4.0)
    assert slower.scaling.scaling_regression is False
    assert slower.cpu_regression is False
    assert slower.has_regression is False
    assert slower.note is None


def test_scaling_stops_on_memory_cap_and_non_return_kinds():
    pair = make_pair("def f(items: list) -> int:\n    return len(items)\n")
    samples = [(([1, 2, 3],), {})]

    def mem_cap(m, q, args, kwargs):
        n = len(args[0])
        peak = 60_000_000 if n >= 256 else 1000 + 10 * n
        return FakeStats(peak_mem_bytes=peak, cpu_median_us=10.0 * n)

    result = profile_function(pair, ProfilingWorker(mem_cap), ProfilingWorker(mem_cap),
                              samples, cfg(), 1729)
    assert result is not None and result.scaling is not None
    assert result.scaling.sizes == (32, 64, 128, 256)

    for kind in ("io", "timeout", "crash", "raise"):
        def fail_fn(m, q, args, kwargs, kind=kind):
            if len(args[0]) >= 256:
                return FakeStats(kind=kind)
            return FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0)

        result = profile_function(pair, ProfilingWorker(fail_fn), ProfilingWorker(fail_fn),
                                  samples, cfg(), 1729)
        assert result is not None and result.scaling is not None
        assert result.scaling.sizes == (32, 64, 128)
        assert result.scaling.scaling_regression is False


def test_scaling_retries_with_cycling_elements_when_both_sides_raise():
    pair = make_pair("def f(items: list) -> int:\n    return len(items)\n")
    samples = [(([1, 2, 3],), {})]

    def distinct_sensitive(m, q, args, kwargs):
        values = args[0]
        if len(values) == len(set(values)) and len(values) >= 64:
            return FakeStats(kind="raise")
        return FakeStats(peak_mem_bytes=1000 + 10 * len(values),
                         cpu_median_us=10.0 * len(values))

    old = ProfilingWorker(distinct_sensitive)
    new = ProfilingWorker(distinct_sensitive)
    result = profile_function(pair, old, new, samples, cfg(), 1729)
    assert result is not None and result.scaling is not None
    assert result.scaling.sizes == COLLECTION_SIZES
    fallback_calls = [c for c in old.calls if len(c["args"][0]) >= 64]
    assert any(len(c["args"][0]) == len(set(c["args"][0])) for c in fallback_calls)
    assert any(len(c["args"][0]) > len(set(c["args"][0])) for c in fallback_calls)

    def always_raise(m, q, args, kwargs):
        if len(args[0]) >= 32:
            return FakeStats(kind="raise")
        return FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0)

    result = profile_function(pair, ProfilingWorker(always_raise), ProfilingWorker(always_raise),
                              samples, cfg(), 1729)
    assert result is not None
    assert result.scaling is None
    assert result.samples_profiled == 1


def test_scaling_int_str_and_kwargs_parameters():
    int_pair = make_pair("def f(n: int) -> int:\n    return n\n")
    old = ProfilingWorker(lambda m, q, a, k: FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0))
    new = ProfilingWorker(lambda m, q, a, k: FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0))
    result = profile_function(int_pair, old, new, [((3,), {})], cfg(), 1729)
    assert result is not None and result.scaling is not None
    assert result.scaling.param == "n"
    assert result.scaling.sizes == INT_SIZES
    scaled_sizes = [c["args"][0] for c in old.calls if c["args"][0] != 3]
    assert scaled_sizes == list(INT_SIZES)

    str_pair = make_pair("def f(s: str) -> int:\n    return len(s)\n")
    old = ProfilingWorker(lambda m, q, a, k: FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0))
    new = ProfilingWorker(lambda m, q, a, k: FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0))
    result = profile_function(str_pair, old, new, [(("ab",), {})], cfg(), 1729)
    assert result is not None and result.scaling is not None
    assert result.scaling.param == "s"
    assert result.scaling.sizes == COLLECTION_SIZES
    scaled = [c["args"][0] for c in old.calls if len(c["args"][0]) >= 32]
    assert [len(s) for s in scaled] == list(COLLECTION_SIZES)
    assert all(set(s) <= {"a", "b"} for s in scaled)

    kw_pair = make_pair("def f(a, *, items):\n    return len(items)\n")
    old = ProfilingWorker(lambda m, q, a, k: FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0))
    new = ProfilingWorker(lambda m, q, a, k: FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0))
    result = profile_function(kw_pair, old, new, [((), {"items": [1, 2]})], cfg(), 1729)
    assert result is not None and result.scaling is not None
    assert result.scaling.param == "items"
    assert [len(c["kwargs"]["items"]) for c in old.calls] == [2, *COLLECTION_SIZES]


def test_profile_function_disabled_legacy_empty_and_budget():
    pair = make_pair("def f(x: float) -> float:\n    return x\n")
    samples = [((1.5,), {})]
    old = ProfilingWorker(lambda m, q, a, k: FakeStats())
    new = ProfilingWorker(lambda m, q, a, k: FakeStats())

    assert profile_function(pair, old, new, samples, cfg(profile_resources=False), 1729) is None
    assert old.calls == []
    assert profile_function(pair, old, new, [], cfg(), 1729) is None
    assert old.calls == []
    assert profile_function(pair, object(), object(), samples, cfg(), 1729) is None
    assert profile_function(pair, old, new, samples, cfg(profile_budget_s=0.0), 1729) is None
    assert old.calls == []

    def boom(m, q, a, k):
        raise RuntimeError("worker broke")

    assert profile_function(pair, ProfilingWorker(boom), ProfilingWorker(boom),
                            samples, cfg(), 1729) is None

    for kind in ("io", "timeout", "crash", "raise"):
        bad = ProfilingWorker(lambda m, q, a, k, kind=kind: FakeStats(kind=kind))
        assert profile_function(pair, bad, bad, samples, cfg(), 1729) is None

    old = ProfilingWorker(lambda m, q, a, k: FakeStats())
    new = ProfilingWorker(lambda m, q, a, k: FakeStats())
    result = profile_function(pair, old, new, samples, cfg(timeout_s=2.0), 1729)
    assert result is not None
    assert old.calls[0]["budget_s"] == pytest.approx(0.5)
    assert new.calls[0]["budget_s"] == pytest.approx(0.5)
    assert old.calls[0]["seed"] == new.calls[0]["seed"]
    first_seed = old.calls[0]["seed"]

    old2 = ProfilingWorker(lambda m, q, a, k: FakeStats())
    new2 = ProfilingWorker(lambda m, q, a, k: FakeStats())
    profile_function(pair, old2, new2, samples, cfg(timeout_s=0.4), 1729)
    assert old2.calls[0]["budget_s"] == pytest.approx(0.3)
    assert old2.calls[0]["seed"] == first_seed

    old3 = ProfilingWorker(lambda m, q, a, k: FakeStats())
    new3 = ProfilingWorker(lambda m, q, a, k: FakeStats())
    profile_function(pair, old3, new3, samples, cfg(), 1730)
    assert old3.calls[0]["seed"] != first_seed


def test_profile_function_module_names_use_old_and_new_paths():
    pair = make_pair("def f(x: float) -> float:\n    return x\n",
                     path="pkg/newmod.py", old_path="pkg/oldmod.py")
    old = ProfilingWorker(lambda m, q, a, k: FakeStats())
    new = ProfilingWorker(lambda m, q, a, k: FakeStats())
    profile_function(pair, old, new, [((1.5,), {})], cfg(), 1729)
    assert old.calls[0]["module"] == "pkg.oldmod"
    assert new.calls[0]["module"] == "pkg.newmod"
    assert old.calls[0]["qualname"] == "f"
    assert new.calls[0]["qualname"] == "f"


def test_profile_deterministic_fields_repeat_across_runs():
    pair = make_pair("def f(items: list) -> int:\n    return len(items)\n")
    samples = [(([1, 2],), {})]

    def old_fn(m, q, a, k):
        n = len(a[0])
        return FakeStats(peak_mem_bytes=100 + 2 * n, cpu_median_us=10.0 * n)

    def new_fn(m, q, a, k):
        n = len(a[0])
        return FakeStats(peak_mem_bytes=100 + 3 * n, cpu_median_us=12.0 * n)

    first = profile_function(pair, ProfilingWorker(old_fn), ProfilingWorker(new_fn),
                             samples, cfg(), 1729)
    second = profile_function(pair, ProfilingWorker(old_fn), ProfilingWorker(new_fn),
                              samples, cfg(), 1729)
    assert first is not None and second is not None
    assert first.samples_profiled == second.samples_profiled
    assert first.old_peak_mem_bytes == second.old_peak_mem_bytes
    assert first.new_peak_mem_bytes == second.new_peak_mem_bytes
    assert first.mem_ratio == second.mem_ratio
    assert first.scaling == second.scaling


def test_fit_complexity_class_identifies_all_classes():
    series = {
        "O(1)": lambda n: 1234.0,
        "O(log n)": lambda n: 1000.0 * math.log2(n) + 5000.0,
        "O(n)": lambda n: 100.0 * n + 50.0,
        "O(n^2)": lambda n: 0.5 * n * n + 10.0,
        "O(n^3+)": lambda n: 0.001 * n * n * n + 100.0,
    }
    for sizes in ((32, 64, 128, 256, 512), COLLECTION_SIZES):
        for name, fn in series.items():
            values = [fn(float(n)) for n in sizes]
            fit = fit_complexity_class(sizes, values)
            assert fit is not None, (sizes, name)
            assert fit[0] == name, (sizes, name, fit)
            assert fit[1] >= 0.99, (sizes, name, fit)
        curved = [1000.0 * n * (math.log2(n) - 5.0) + 50000.0 for n in sizes]
        fit = fit_complexity_class(sizes, curved)
        assert fit is not None and fit[0] == "O(n log n)", (sizes, fit)
        assert fit[1] >= 0.99
        pure = [1000.0 * n * math.log2(n) + 50000.0 for n in sizes]
        pure_fit = fit_complexity_class(sizes, pure)
        assert pure_fit is not None and pure_fit[1] >= 0.99
        assert pure_fit[0] in ("O(n)", "O(n log n)")
    small = (2, 4, 8, 16, 32, 64)
    small_fit = fit_complexity_class(small, [n * math.log2(n) for n in small])
    assert small_fit is not None and small_fit[0] == "O(n log n)"
    assert small_fit[1] == pytest.approx(1.0)


def test_fit_complexity_class_flat_and_invalid_inputs():
    flat = fit_complexity_class((32, 64, 128, 256), [1000.0, 1002.0, 1004.0, 1003.0])
    assert flat == ("O(1)", 1.0)
    assert fit_complexity_class((32, 64), [1.0, 2.0]) is None
    assert fit_complexity_class((32, 64, 128), [1.0, 2.0]) is None
    assert fit_complexity_class((32, 64, 128), [1.0, float("nan"), 3.0]) is None
    assert fit_complexity_class((32, 64, 128), [1.0, float("inf"), 3.0]) is None
    assert fit_complexity_class((32, 64, 128), [1.0, -2.0, 3.0]) is None
    assert fit_complexity_class((0, 64, 128), [1.0, 2.0, 3.0]) is None
    assert fit_complexity_class((32, 64, 128), [300.0, 200.0, 100.0]) is None


def test_opcode_regression_is_deterministic_and_reported():
    pair = make_pair("def f(items: list) -> int:\n    return len(items)\n")
    samples = [(([1, 2, 3],), {})]

    def old_fn(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=1000 + n, cpu_median_us=10.0 * n, opcodes=100 * n)

    def new_fn(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=1000 + n, cpu_median_us=10.0 * n, opcodes=600 * n)

    first = profile_function(pair, ProfilingWorker(old_fn), ProfilingWorker(new_fn),
                             samples, cfg(), 1729)
    second = profile_function(pair, ProfilingWorker(old_fn), ProfilingWorker(new_fn),
                              samples, cfg(), 1729)
    assert first is not None and second is not None
    assert first.old_opcodes == 300
    assert first.new_opcodes == 1800
    assert first.opcode_ratio == pytest.approx(6.0)
    assert first.opcode_regression is True
    assert first.has_regression is True
    assert first.note is not None and "opcodes" in first.note
    assert "not a complexity proof" in first.note
    assert not BANNED.search(first.note)
    assert (
        first.old_opcodes,
        first.new_opcodes,
        first.opcode_ratio,
        first.opcode_regression,
    ) == (
        second.old_opcodes,
        second.new_opcodes,
        second.opcode_ratio,
        second.opcode_regression,
    )
    assert first.scaling is not None
    assert first.scaling.fit_metric == "opcodes"
    assert first.scaling.old_opcode_growth == pytest.approx(4.0)
    assert first.scaling.new_opcode_growth == pytest.approx(4.0)
    assert first.scaling.scaling_regression is False
    assert [p.old_opcodes for p in first.scaling.points] == [100 * n for n in COLLECTION_SIZES]
    assert [p.new_opcodes for p in first.scaling.points] == [600 * n for n in COLLECTION_SIZES]

    floored = profile_function(pair, ProfilingWorker(old_fn), ProfilingWorker(new_fn),
                               samples, cfg(min_opcodes=1_000_000), 1729)
    assert floored is not None
    assert floored.opcode_regression is False
    assert floored.opcode_ratio == pytest.approx(6.0)


def test_opcode_scaling_regression_and_early_stop():
    pair = make_pair("def f(items: list) -> int:\n    return len(items)\n")
    samples = [(([1, 2, 3],), {})]

    def old_fn(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=1000, cpu_median_us=100.0, opcodes=10 * n)

    def new_fn(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=1000, cpu_median_us=100.0, opcodes=(n * n) // 2)

    result = profile_function(pair, ProfilingWorker(old_fn), ProfilingWorker(new_fn),
                              samples, cfg(), 1729)
    assert result is not None and result.scaling is not None
    scaling = result.scaling
    assert scaling.sizes == COLLECTION_SIZES
    assert scaling.fit_metric == "opcodes"
    assert scaling.old_opcode_growth == pytest.approx(4.0)
    assert scaling.new_opcode_growth == pytest.approx(16.0)
    assert scaling.scaling_regression is True
    assert scaling.old_class == "O(n)"
    assert scaling.new_class == "O(n^2)"
    assert scaling.old_r_squared == pytest.approx(1.0)
    assert scaling.new_r_squared == pytest.approx(1.0)
    assert result.opcode_regression is True
    assert result.cpu_regression is False
    assert result.mem_regression is False
    assert result.note is not None and "opcodes/scaling" in result.note

    def old_cap(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0, opcodes=100 * n)

    def new_cap(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0, opcodes=20 * n * n)

    capped = profile_function(pair, ProfilingWorker(old_cap), ProfilingWorker(new_cap),
                              samples, cfg(), 1729)
    assert capped is not None and capped.scaling is not None
    assert capped.scaling.sizes == (32, 64, 128, 256)
    assert capped.scaling.points[-1].size == 256
    assert capped.scaling.points[-1].new_opcodes > _MAX_SCALING_OPCODES
    assert 512 not in capped.scaling.sizes
    assert 1024 not in capped.scaling.sizes

    old_worker = ProfilingWorker(old_cap)
    new_worker = ProfilingWorker(new_cap)
    old_worker.profile_fn, new_worker.profile_fn = new_cap, old_cap
    old_capped = profile_function(pair, old_worker, new_worker, samples, cfg(), 1729)
    assert old_capped is not None and old_capped.scaling is not None
    assert old_capped.scaling.sizes == (32, 64, 128, 256)
    assert old_capped.scaling.points[-1].old_opcodes > _MAX_SCALING_OPCODES


def test_cpu_fallback_for_c_builtin_quadratic_loop():
    pair = make_pair("def f(items: list) -> int:\n    return len(items)\n")
    samples = [(([1, 2, 3],), {})]

    def old_fn(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0 * n, opcodes=100 * n)

    def new_fn(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=1000, cpu_median_us=(n * n) / 30.0, opcodes=100 * n)

    result = profile_function(pair, ProfilingWorker(old_fn), ProfilingWorker(new_fn),
                              samples, cfg(), 1729)
    assert result is not None and result.scaling is not None
    scaling = result.scaling
    assert scaling.sizes == COLLECTION_SIZES
    assert scaling.old_opcode_growth == pytest.approx(4.0)
    assert scaling.new_opcode_growth == pytest.approx(4.0)
    assert scaling.old_cpu_growth == pytest.approx(4.0)
    assert scaling.new_cpu_growth == pytest.approx(16.0)
    assert scaling.scaling_regression is True
    assert scaling.fit_metric == "cpu_us"
    assert scaling.old_class == "O(n)"
    assert scaling.new_class == "O(n^2)"
    assert scaling.old_r_squared == pytest.approx(1.0)
    assert scaling.new_r_squared == pytest.approx(1.0)
    assert result.opcode_regression is False
    assert result.cpu_regression is False
    assert result.mem_regression is False
    assert result.note is not None and "scaling" in result.note
    assert "opcodes" not in result.note


def test_legacy_worker_without_opcodes_falls_back_to_cpu():
    pair = make_pair("def f(items: list) -> int:\n    return len(items)\n")
    samples = [(([1, 2, 3],), {})]

    def old_fn(m, q, args, kwargs):
        n = len(args[0])
        return LegacyStats(peak_mem_bytes=1000, cpu_median_us=10.0 * n)

    def new_fn(m, q, args, kwargs):
        n = len(args[0])
        return LegacyStats(peak_mem_bytes=1000, cpu_median_us=10.0 * n)

    result = profile_function(pair, ProfilingWorker(old_fn), ProfilingWorker(new_fn),
                              samples, cfg(), 1729)
    assert result is not None and result.scaling is not None
    assert result.old_opcodes is None
    assert result.new_opcodes is None
    assert result.opcode_ratio is None
    assert result.opcode_regression is False
    assert result.scaling.fit_metric == "cpu_us"
    assert result.scaling.old_opcode_growth is None
    assert result.scaling.new_opcode_growth is None
    assert result.scaling.old_class == "O(n)"
    assert result.scaling.new_class == "O(n)"
    assert all(
        p.old_opcodes is None and p.new_opcodes is None for p in result.scaling.points
    )
    assert result.has_regression is False


@pytest.mark.parametrize("bad", [True, False, -1, "100", 1.5])
def test_invalid_opcode_values_are_treated_as_missing(bad):
    pair = make_pair("def f(x: float) -> float:\n    return x\n")
    old = ProfilingWorker(lambda m, q, a, k: FakeStats(opcodes=bad))
    new = ProfilingWorker(lambda m, q, a, k: FakeStats(opcodes=bad))
    result = profile_function(pair, old, new, [((1.5,), {})], cfg(), 1729)
    assert result is not None
    assert result.old_opcodes is None
    assert result.new_opcodes is None
    assert result.opcode_ratio is None
    assert result.opcode_regression is False


def test_opcode_point_fallback_and_zero_old_opcodes():
    pair = make_pair("def f(items: list) -> int:\n    return len(items)\n")
    samples = [(([1, 2, 3],), {})]

    def old_zero(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0, opcodes=0)

    def new_lin(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0, opcodes=100 * n)

    result = profile_function(pair, ProfilingWorker(old_zero), ProfilingWorker(new_lin),
                              samples, cfg(), 1729)
    assert result is not None
    assert result.old_opcodes == 0
    assert result.new_opcodes == 100 * COLLECTION_SIZES[-1]
    assert result.opcode_ratio is None
    assert result.opcode_regression is False

    def old_low(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0, opcodes=10 * n)

    def new_low(m, q, args, kwargs):
        n = len(args[0])
        return FakeStats(peak_mem_bytes=1000, cpu_median_us=10.0, opcodes=20 * n)

    result = profile_function(
        pair,
        ProfilingWorker(old_low),
        ProfilingWorker(new_low),
        samples,
        cfg(min_opcodes=10_000_000),
        1729,
    )
    assert result is not None
    assert result.old_opcodes == 10 * COLLECTION_SIZES[-1]
    assert result.new_opcodes == 20 * COLLECTION_SIZES[-1]
    assert result.opcode_ratio == pytest.approx(2.0)
    assert result.opcode_regression is False

"""Resource fixtures: load metadata, static purity, behavior, local measurements, and judge()."""
from __future__ import annotations

import ast
import copy
import gc
import importlib.util
import statistics
import time
import tracemalloc
from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from seam_diff.model import (
    Config,
    FunctionPair,
    FunctionResult,
    Receipt,
    ResourceProfile,
    ScalingPoint,
    ScalingProbe,
    Span,
    Verdict,
)
from seam_diff.purity import static_scan
from tests.test_wording import BANNED, offending_lines
from tools.fixtures import Case, judge, load_cases

ROOT = Path(__file__).resolve().parent.parent
PAIRS = ROOT / "fixtures" / "pairs"
RESOURCE_CASES = load_cases(only="resource__*")
BY_NAME = {case.name: case for case in RESOURCE_CASES}

FIXTURES = [
    "resource__mem_bloat_list",
    "resource__mem_bloat_strings",
    "resource__scaling_dedupe",
    "resource__scaling_pairs",
    "resource__clean_normalize",
    "resource__clean_totals",
]

FUNCTIONS = {
    "resource__mem_bloat_list": "sum_squares",
    "resource__mem_bloat_strings": "count_long_words",
    "resource__scaling_dedupe": "unique_preserve_order",
    "resource__scaling_pairs": "count_matching_pairs",
    "resource__clean_normalize": "normalize_labels",
    "resource__clean_totals": "running_totals",
}

STRATEGIES = {
    "resource__mem_bloat_list": st.lists(st.integers(min_value=-100, max_value=100), max_size=10),
    "resource__mem_bloat_strings": st.tuples(
        st.lists(st.text(alphabet="abcXYZ 012", max_size=10), max_size=10),
        st.integers(min_value=1, max_value=6),
    ),
    "resource__scaling_dedupe": st.lists(st.text(alphabet="abcXYZ ", max_size=8), max_size=10),
    "resource__scaling_pairs": st.lists(st.integers(min_value=-20, max_value=20), max_size=12),
    "resource__clean_normalize": st.lists(st.text(alphabet=" abAB", max_size=12), max_size=10),
    "resource__clean_totals": st.lists(st.integers(min_value=-1000, max_value=1000), max_size=15),
}

EDGE_CASES = {
    "resource__mem_bloat_list": [
        (([],), {}),
        (([5],), {}),
        (([-3, -3, 0],), {}),
        (([10**9, -(10**9)],), {}),
    ],
    "resource__mem_bloat_strings": [
        (([],), {}),
        ((["abc"],), {}),
        ((["a", "bbb", "cc"],), {"min_len": 2}),
        ((["  ", "\u00e9\u00e9\u00e9", "ab"],), {}),
        ((["", "  x  ", "yy"],), {"min_len": 3}),
    ],
    "resource__scaling_dedupe": [
        (([],), {}),
        ((["a"],), {}),
        ((["b", "a", "b", "c", "a"],), {}),
        ((["\u00e9", "e\u0301", "\u00e9", " "],), {}),
    ],
    "resource__scaling_pairs": [
        (([],), {}),
        (([1],), {}),
        (([1, 1, 1],), {}),
        (([-1, 0, -1, 2, 2, 2],), {}),
    ],
    "resource__clean_normalize": [
        (([],), {}),
        ((["  Hello  "],), {}),
        ((["", "   ", "A", " a "],), {}),
        ((["\u00c9t\u00c9", " ", "\u00df"],), {}),
    ],
    "resource__clean_totals": [
        (([],), {}),
        (([7],), {}),
        (([-1, -2, 3],), {}),
        (([0, 0, 0],), {}),
    ],
}


def _load_function(case: Case, side: str):
    path = PAIRS / case.name / f"{side}.py"
    spec = importlib.util.spec_from_file_location(f"_resfx_{case.name}_{side}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return getattr(module, case.function)


def _function_node(src: str, name: str) -> ast.FunctionDef:
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"missing function {name}")


def _outcome(fn, args, kwargs):
    try:
        return ("return", fn(*args, **kwargs))
    except Exception as exc:  # noqa: BLE001
        return ("raise", type(exc).__name__, str(exc))


def _inputs(name: str, n: int) -> tuple:
    if name == "resource__mem_bloat_list":
        return (list(range(n)),)
    if name == "resource__mem_bloat_strings":
        return ([f"word{i:04d}" for i in range(n)],)
    if name == "resource__scaling_dedupe":
        return ([f"item{i:04d}" for i in range(n)],)
    if name == "resource__scaling_pairs":
        return (list(range(n)),)
    if name == "resource__clean_normalize":
        return ([f"  Label {i}  " for i in range(n)],)
    if name == "resource__clean_totals":
        return (list(range(n)),)
    raise AssertionError(name)


def _measure_peak_mem(fn, args) -> int:
    gc.collect()
    local = copy.deepcopy(args)
    was_enabled = gc.isenabled()
    gc.disable()
    tracemalloc.start()
    result = None
    try:
        result = fn(*local)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        if was_enabled:
            gc.enable()
    del result, local
    gc.collect()
    return peak


def _measure_cpu_us(fn, args, repeats: int = 9) -> float:
    warm = copy.deepcopy(args)
    fn(*warm)
    del warm
    samples = []
    for _ in range(repeats):
        local = copy.deepcopy(args)
        t0 = time.perf_counter_ns()
        result = fn(*local)
        t1 = time.perf_counter_ns()
        del result, local
        samples.append((t1 - t0) / 1000.0)
    return statistics.median(samples)


@pytest.fixture(scope="module")
def measurements() -> dict[str, dict]:
    data: dict[str, dict] = {}
    for name in FIXTURES:
        case = BY_NAME[name]
        old = _load_function(case, "old")
        new = _load_function(case, "new")
        sizes: dict[int, dict[str, float | int]] = {}
        for n in (64, 256, 1024):
            args = _inputs(name, n)
            old_peak = _measure_peak_mem(old, args)
            new_peak = _measure_peak_mem(new, args)
            old_cpu = _measure_cpu_us(old, args)
            new_cpu = _measure_cpu_us(new, args)
            sizes[n] = {
                "old_peak": old_peak,
                "new_peak": new_peak,
                "mem_ratio": new_peak / old_peak if old_peak else None,
                "mem_delta": new_peak - old_peak,
                "old_cpu": old_cpu,
                "new_cpu": new_cpu,
                "cpu_ratio": new_cpu / old_cpu if old_cpu else None,
            }
        data[name] = sizes
    return data


def test_resource_cases_load_with_expected_fields():
    assert len(RESOURCE_CASES) == 6
    assert sorted(case.name for case in RESOURCE_CASES) == sorted(FIXTURES)
    for name in FIXTURES:
        case = BY_NAME[name]
        assert case.function == FUNCTIONS[name]
        assert case.expect == "NO_DIVERGENCE_FOUND"
        assert case.mutate is False
        if name in ("resource__mem_bloat_list", "resource__mem_bloat_strings"):
            assert case.expect_resource_regression is True
            assert case.expect_mem_regression is True
            assert case.expect_cpu_regression is None
            assert case.expect_scaling_regression is None
        elif name in ("resource__scaling_dedupe", "resource__scaling_pairs"):
            assert case.expect_resource_regression is True
            assert case.expect_cpu_regression is True
            assert case.expect_scaling_regression is True
            assert case.expect_mem_regression is None
        else:
            assert case.expect_resource_regression is False
            assert case.expect_mem_regression is False
            assert case.expect_cpu_regression is False
            assert case.expect_scaling_regression is False
    other = load_cases(only="same__squares")[0]
    assert other.expect_resource_regression is None
    assert other.expect_mem_regression is None
    assert other.expect_cpu_regression is None
    assert other.expect_scaling_regression is None
    assert other.expect_opcode_regression is None
    assert other.expect_new_class is None
    for name in FIXTURES:
        assert BY_NAME[name].expect_opcode_regression is None
        assert BY_NAME[name].expect_new_class is None


@pytest.mark.parametrize("name", FIXTURES)
def test_resource_fixture_has_distinct_ast_and_no_banned_words(name):
    case = BY_NAME[name]
    old_node = _function_node(case.old_src, case.function)
    new_node = _function_node(case.new_src, case.function)
    assert ast.dump(old_node, include_attributes=False) != ast.dump(new_node, include_attributes=False)
    toml_text = (PAIRS / name / "case.toml").read_text(encoding="utf-8")
    assert BANNED.search(name) is None
    for text in (case.old_src, case.new_src, toml_text):
        assert offending_lines(text) == []
        assert BANNED.search(text) is None


@pytest.mark.parametrize("name", FIXTURES)
def test_resource_fixture_static_scan_is_pure(name):
    case = BY_NAME[name]
    old_node = _function_node(case.old_src, case.function)
    new_node = _function_node(case.new_src, case.function)
    old_src = ast.get_source_segment(case.old_src, old_node)
    new_src = ast.get_source_segment(case.new_src, new_node)
    pair = FunctionPair(
        id=case.id,
        path=f"fx/{name}.py",
        old_path=f"fx/{name}.py",
        qualname=case.function,
        old_src=old_src,
        new_src=new_src,
        old_span=Span(old_node.lineno, old_node.end_lineno or old_node.lineno),
        new_span=Span(new_node.lineno, new_node.end_lineno or new_node.lineno),
        status="modified",
        signature_compat="same",
        callable_kind="function",
        complexity=1,
    )
    report = static_scan(pair, old_module_src=case.old_src, new_module_src=case.new_src)
    assert report.pure is True
    assert report.static_flags == ()


@pytest.mark.parametrize("name", FIXTURES)
def test_resource_fixture_edge_cases_match(name):
    case = BY_NAME[name]
    old = _load_function(case, "old")
    new = _load_function(case, "new")
    for args, kwargs in EDGE_CASES[name]:
        assert _outcome(old, args, kwargs) == _outcome(new, args, kwargs)


@pytest.mark.parametrize("name", FIXTURES)
def test_resource_fixture_behavior_matches_500_hypothesis_examples(name):
    case = BY_NAME[name]
    old = _load_function(case, "old")
    new = _load_function(case, "new")
    strategy = STRATEGIES[name]
    calls = 0

    @given(strategy)
    @settings(max_examples=550, deadline=None, database=None, derandomize=True)
    def check(sample):
        nonlocal calls
        calls += 1
        if name == "resource__mem_bloat_strings":
            words, min_len = sample
            old_out = _outcome(old, (words, min_len), {})
            new_out = _outcome(new, (words, min_len), {})
        else:
            old_out = _outcome(old, (sample,), {})
            new_out = _outcome(new, (sample,), {})
        assert old_out == new_out

    check()
    assert calls >= 500


def _scaling_flags(values: dict[int, dict[str, float | int]]) -> dict[str, bool | float]:
    p64, p256, p1024 = values[64], values[256], values[1024]
    mem_ratio_1024 = p1024["mem_ratio"]
    mem_regression = bool(
        mem_ratio_1024 is not None
        and mem_ratio_1024 >= 3.0
        and p1024["mem_delta"] >= 65536
    )
    cpu_ratio_1024 = p1024["cpu_ratio"]
    cpu_regression = bool(
        cpu_ratio_1024 is not None
        and cpu_ratio_1024 >= 5.0
        and p1024["new_cpu"] >= 500.0
    )
    ratio = 1024 / 256
    old_growth = (p1024["old_cpu"] / p256["old_cpu"]) ** (4.0 / ratio)
    new_growth = (p1024["new_cpu"] / p256["new_cpu"]) ** (4.0 / ratio)
    scaling_regression = bool(
        new_growth >= max(old_growth, 1.0) * 2.5
        and new_growth >= 3.5
        and p1024["new_cpu"] >= 2000.0
    )
    del p64
    return {
        "resource": mem_regression or cpu_regression or scaling_regression,
        "mem": mem_regression,
        "cpu": cpu_regression,
        "scaling": scaling_regression,
        "old_growth": old_growth,
        "new_growth": new_growth,
    }


@pytest.mark.parametrize("name", FIXTURES)
def test_resource_fixture_local_measurements_match_case(measurements, name):
    case = BY_NAME[name]
    values = measurements[name]
    flags = _scaling_flags(values)
    expectations = {
        "resource": case.expect_resource_regression,
        "mem": case.expect_mem_regression,
        "cpu": case.expect_cpu_regression,
        "scaling": case.expect_scaling_regression,
    }
    for label, expected in expectations.items():
        if expected is not None:
            assert flags[label] is expected, (name, label, flags, values)

    if case.expect_mem_regression is True:
        for n in (64, 256, 1024):
            point = values[n]
            assert point["mem_ratio"] >= 3.0
            assert point["mem_delta"] >= 65536
    if case.expect_cpu_regression is True:
        point = values[1024]
        assert point["cpu_ratio"] >= 5.0
        assert point["new_cpu"] >= 500.0
    if case.expect_scaling_regression is True:
        point = values[1024]
        assert point["new_cpu"] >= 2000.0
        assert flags["new_growth"] >= 3.5
        assert flags["new_growth"] >= max(flags["old_growth"], 1.0) * 2.5
    if case.expect_resource_regression is False:
        assert values[1024]["new_cpu"] < 2000.0
        for n in (64, 256, 1024):
            point = values[n]
            assert point["mem_ratio"] < 3.0
            assert point["mem_delta"] < 65536
            ratio = point["cpu_ratio"]
            assert ratio is None or point["new_cpu"] < 500.0 or ratio < 5.0


def _pair_for(case: Case) -> FunctionPair:
    return FunctionPair(
        id=case.id,
        path=f"fx/{case.name}.py",
        old_path=f"fx/{case.name}.py",
        qualname=case.function,
        old_src=case.old_src,
        new_src=case.new_src,
        old_span=Span(1, 1),
        new_span=Span(1, 1),
        status="modified",
        signature_compat="same",
        callable_kind="function",
        complexity=1,
    )


def _receipt_for(case: Case, resources: ResourceProfile | None) -> Receipt:
    result = FunctionResult(
        pair=_pair_for(case),
        verdict=Verdict.NO_DIVERGENCE_FOUND,
        inputs_run=500,
        resources=resources,
    )
    return Receipt(
        repo="example/repo",
        base_sha="0" * 40,
        head_sha="1" * 40,
        seed=1729,
        config=Config(),
        results=(result,),
        started_at="2026-01-01T00:00:00Z",
        elapsed_s=0.1,
    )


def _profile(
    *,
    mem: bool = False,
    cpu: bool = False,
    scaling: bool | None = False,
    opcode: bool = False,
    new_class: str | None = None,
) -> ResourceProfile:
    probe = None
    if scaling is not None:
        probe = ScalingProbe(
            param="xs",
            sizes=(64, 256, 1024),
            points=(
                ScalingPoint(64, 100, 100 if not scaling else 400, 10.0, 10.0 if not scaling else 40.0),
                ScalingPoint(256, 200, 200 if not scaling else 2000, 20.0, 20.0 if not scaling else 400.0),
                ScalingPoint(1024, 300, 300 if not scaling else 9000, 40.0, 40.0 if not scaling else 9000.0),
            ),
            scaling_regression=scaling,
            new_class=new_class,
        )
    return ResourceProfile(
        samples_profiled=2,
        old_peak_mem_bytes=1000,
        new_peak_mem_bytes=200000 if mem else 1100,
        mem_ratio=200.0 if mem else 1.1,
        mem_regression=mem,
        old_cpu_median_us=100.0,
        new_cpu_median_us=10000.0 if cpu else 110.0,
        cpu_ratio=100.0 if cpu else 1.1,
        cpu_regression=cpu,
        old_opcodes=1000,
        new_opcodes=20000 if opcode else 1100,
        opcode_ratio=20.0 if opcode else 1.1,
        opcode_regression=opcode,
        scaling=probe,
    )


def test_judge_accepts_matching_resource_profiles():
    for name in FIXTURES:
        case = BY_NAME[name]
        if case.expect_mem_regression is True:
            profile = _profile(mem=True)
        elif case.expect_cpu_regression is True or case.expect_scaling_regression is True:
            profile = _profile(cpu=True, scaling=True)
        else:
            profile = _profile()
        assert judge(case, _receipt_for(case, profile)) is None, name


def test_judge_fails_when_resource_profile_is_missing():
    for name in FIXTURES:
        case = BY_NAME[name]
        problem = judge(case, _receipt_for(case, None))
        assert problem == "expected resource profile, got None", (name, problem)


def test_judge_ignores_resource_fields_when_unspecified():
    case = BY_NAME["resource__clean_totals"]
    relaxed = replace(
        case,
        expect_resource_regression=None,
        expect_mem_regression=None,
        expect_cpu_regression=None,
        expect_scaling_regression=None,
        expect_opcode_regression=None,
        expect_new_class=None,
    )
    assert judge(relaxed, _receipt_for(case, None)) is None


def test_judge_reports_resource_flag_mismatches():
    mem_case = BY_NAME["resource__mem_bloat_list"]
    problem = judge(mem_case, _receipt_for(mem_case, _profile(mem=False, cpu=True)))
    assert problem == "expected mem regression True, got False", problem

    problem = judge(mem_case, _receipt_for(mem_case, _profile(mem=True)))
    assert problem is None, problem

    clean_case = BY_NAME["resource__clean_normalize"]
    problem = judge(clean_case, _receipt_for(clean_case, _profile(mem=True)))
    assert problem == "expected resource regression False, got True", problem

    problem = judge(clean_case, _receipt_for(clean_case, _profile(cpu=True, scaling=False)))
    assert problem == "expected resource regression False, got True", problem

    problem = judge(clean_case, _receipt_for(clean_case, _profile(scaling=True)))
    assert problem == "expected resource regression False, got True", problem

    problem = judge(clean_case, _receipt_for(clean_case, _profile(scaling=None)))
    assert problem is None, problem

    dedupe_case = BY_NAME["resource__scaling_dedupe"]
    problem = judge(
        dedupe_case,
        _receipt_for(dedupe_case, _profile(cpu=True, scaling=None)),
    )
    assert problem == "expected scaling regression True, got False", problem

    problem = judge(
        dedupe_case,
        _receipt_for(dedupe_case, _profile(cpu=False, scaling=True)),
    )
    assert problem == "expected cpu regression True, got False", problem

    problem = judge(
        dedupe_case,
        _receipt_for(dedupe_case, _profile(mem=False, cpu=False, scaling=False)),
    )
    assert problem == "expected resource regression True, got False", problem


def test_judge_scaling_only_resource_regression_sets_has_regression():
    profile = _profile(mem=False, cpu=False, scaling=True)
    assert profile.has_regression is True
    clean_case = BY_NAME["resource__clean_totals"]
    problem = judge(clean_case, _receipt_for(clean_case, profile))
    assert problem == "expected resource regression False, got True", problem


def test_load_cases_reads_opcode_and_class_expectations(tmp_path):
    case_dir = tmp_path / "resource__synthetic"
    case_dir.mkdir()
    (case_dir / "old.py").write_text("def f(xs: list) -> int:\n    return len(xs)\n", encoding="utf-8")
    (case_dir / "new.py").write_text("def f(xs: list) -> int:\n    return len(xs) + 1\n", encoding="utf-8")
    (case_dir / "case.toml").write_text(
        'function = "f"\n'
        'expect = "NO_DIVERGENCE_FOUND"\n'
        "expect_opcode_regression = true\n"
        'expect_new_class = "O(n^2)"\n',
        encoding="utf-8",
    )
    loaded = load_cases(tmp_path)
    assert len(loaded) == 1
    assert loaded[0].expect_opcode_regression is True
    assert loaded[0].expect_new_class == "O(n^2)"


def test_judge_checks_opcode_regression_and_new_class():
    case = BY_NAME["resource__clean_totals"]
    opcode_case = replace(
        case,
        expect_resource_regression=None,
        expect_opcode_regression=True,
        expect_new_class="O(n^2)",
    )
    matching = _profile(opcode=True, scaling=False, new_class="O(n^2)")
    assert judge(opcode_case, _receipt_for(case, matching)) is None

    problem = judge(opcode_case, _receipt_for(case, _profile(opcode=False, new_class="O(n^2)")))
    assert problem == "expected opcode regression True, got False", problem

    problem = judge(opcode_case, _receipt_for(case, _profile(opcode=True, new_class="O(n)")))
    assert problem == "expected new class O(n^2), got O(n)", problem

    problem = judge(opcode_case, _receipt_for(case, None))
    assert problem == "expected resource profile, got None", problem

    no_scaling = _profile(opcode=True, scaling=None, new_class="O(n^2)")
    problem = judge(opcode_case, _receipt_for(case, no_scaling))
    assert problem == "expected new class O(n^2), got None", problem

    class_only = replace(
        case,
        expect_resource_regression=None,
        expect_mem_regression=None,
        expect_cpu_regression=None,
        expect_scaling_regression=None,
        expect_new_class="O(n^2)",
    )
    problem = judge(class_only, _receipt_for(case, None))
    assert problem == "expected resource profile, got None", problem
    assert judge(class_only, _receipt_for(case, _profile(scaling=True, new_class="O(n^2)"))) is None

    opcode_only = replace(
        case,
        expect_resource_regression=None,
        expect_mem_regression=None,
        expect_cpu_regression=None,
        expect_scaling_regression=None,
        expect_opcode_regression=False,
    )
    assert judge(opcode_only, _receipt_for(case, _profile(opcode=False))) is None
    problem = judge(opcode_only, _receipt_for(case, _profile(opcode=True)))
    assert problem == "expected opcode regression False, got True", problem

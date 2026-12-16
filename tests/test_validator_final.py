"""Final validator regression fixes: eval budget, numeric bounds, mutators, filter kwargs, permutations."""
from __future__ import annotations

import ipaddress
import json
import os
import subprocess
import sys
import uuid
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest
from hypothesis import HealthCheck, Phase, given, seed as hyp_seed
from hypothesis import settings as hyp_settings
from hypothesis.strategies import SearchStrategy

import seam_diff.strategy as strat
from seam_diff.differential import run_function
from seam_diff.model import Reason, Strategy, Verdict
from seam_diff.strategy import (
    NoStrategy,
    StrategyError,
    StrategyPlan,
    _eval_override,
    build_plan,
    validate_expr,
)
from tests.test_differential import FakeWorker, MODULE, PURITY, cfg, make_pair

ROOT = Path(__file__).resolve().parent.parent

_CHILD = r"""
import json, sys, time
import seam_diff.strategy as strat
from hypothesis import HealthCheck, Phase, given, seed as hyp_seed, settings

mode = sys.argv[1]
expr = sys.stdin.read()
started = time.monotonic()
result = "ok"
detail = ""
try:
    strategy = strat._eval_override(expr)
except BaseException as exc:
    result = type(exc).__name__
    detail = str(exc)[:300]
else:
    if mode == "draw":
        try:
            @hyp_seed(0)
            @given(value=strategy)
            @settings(max_examples=20, database=None, deadline=None,
                      phases=[Phase.generate], suppress_health_check=list(HealthCheck))
            def prop(value):
                pass
            prop()
        except BaseException as exc:
            result = type(exc).__name__
            detail = str(exc)[:300]
print(json.dumps({"result": result, "detail": detail, "elapsed": time.monotonic() - started}))
"""


def _env() -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + existing if existing else "")
    env.pop("FIREWORKS_API_KEY", None)
    return env


def run_child(mode: str, expr: str) -> dict:
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD, mode],
        input=expr,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
        env=_env(),
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def draw_values(expr: str, examples: int = 20) -> list:
    strategy = _eval_override(expr)
    out: list = []

    @hyp_seed(0)
    @given(value=strategy)
    @hyp_settings(max_examples=examples, database=None, deadline=None,
                  suppress_health_check=list(HealthCheck))
    def prop(value) -> None:
        out.append(value)

    prop()
    return out


# --- fix 1: eval-time budget --------------------------------------------------


@pytest.mark.parametrize("expr", [
    "st.just([len(sorted(range(10000), reverse=True)) for _ in range(10000)])",
    "st.just([sorted(range(10000), key=lambda x: -x)[0] for _ in range(10000)])",
])
def test_eval_time_budget_rejects_expensive_comprehension(expr: str) -> None:
    payload = run_child("eval", expr)
    assert payload["result"] == "StrategyError", payload
    assert payload["elapsed"] < 10.0, payload


def test_eval_budget_state_restored_after_overrun() -> None:
    before = strat._Guarded._steps
    with pytest.raises(StrategyError):
        _eval_override("st.just([len(sorted(range(10000))) for _ in range(3)])")
    assert strat._EVAL_ACTIVE is False
    assert strat._Guarded._started == 0.0
    assert strat._Guarded._steps == before


def test_all_fuzz_legit_expressions_eval() -> None:
    from tools.validator_fuzz import LEGIT

    for expr in LEGIT:
        strategy = _eval_override(expr)
        assert isinstance(strategy, SearchStrategy), expr
    assert strat._EVAL_ACTIVE is False
    assert strat._Guarded._started == 0.0


# --- fix 2: decimals and fractions bounds -------------------------------------


@pytest.mark.parametrize("expr", [
    "st.decimals(min_value='1e999999999', max_value='1e999999999')",
    "st.decimals(min_value='1e1000000', max_value='1e1000000')",
    "st.decimals(max_value='1e999999999')",
    "st.fractions(min_value='1e999999999')",
])
def test_huge_numeric_bounds_rejected_at_eval(expr: str) -> None:
    payload = run_child("eval", expr)
    assert payload["result"] == "StrategyError", payload
    assert payload["elapsed"] < 10.0, payload


@pytest.mark.parametrize("expr,expected_type,low,high", [
    ("st.decimals(0, 10, places=2)", Decimal, Decimal(0), Decimal(10)),
    ("st.decimals(min_value='-1.5', max_value='2.25')", Decimal, Decimal("-1.5"), Decimal("2.25")),
    ("st.fractions(1, 3)", Fraction, Fraction(1), Fraction(3)),
])
def test_legit_numeric_bounds_draw(expr: str, expected_type, low, high) -> None:
    values = draw_values(expr)
    assert len(values) == 20
    assert all(isinstance(value, expected_type) for value in values)
    assert all(low <= value <= high for value in values)


def test_fraction_max_denominator_still_draws() -> None:
    values = draw_values("st.fractions(max_denominator=100)")
    assert len(values) == 20
    assert all(isinstance(value, Fraction) and value.denominator <= 100 for value in values)


def test_numeric_builder_caps() -> None:
    with pytest.raises(StrategyError):
        _eval_override("st.decimals(0, 10, places=1001)")
    with pytest.raises(StrategyError):
        strat._ST_NAMESPACE.fractions(max_denominator=1 << 4096)
    with pytest.raises(StrategyError):
        strat._ST_NAMESPACE.decimals(min_value="1" * 4097)


# --- fix 3: mutating methods removed from SAFE_METHODS ------------------------


def test_shared_container_mutation_rejected_at_validate() -> None:
    expr = "st.just([]).map(lambda xs: (xs.append(1), xs[1])[1])"
    with pytest.raises(StrategyError):
        validate_expr(expr)


@pytest.mark.parametrize("expr", [
    "st.just([]).map(lambda xs: xs.extend([1]) or xs)",
    "st.just([]).map(lambda xs: xs.clear() or xs)",
    "st.just([]).map(lambda xs: xs.sort() or xs)",
    "st.just({}).map(lambda d: d.update({}) or d)",
    "st.just({}).map(lambda d: d.setdefault('a', 1) or d)",
    "st.just(set()).map(lambda s: s.add(1) or s)",
    "st.just(set()).map(lambda s: s.discard(1) or s)",
])
def test_mutating_methods_rejected_at_validate(expr: str) -> None:
    with pytest.raises(StrategyError):
        validate_expr(expr)


def test_safe_methods_has_no_mutators() -> None:
    for name in ("append", "extend", "insert", "pop", "remove", "clear", "sort", "reverse",
                 "update", "setdefault", "popitem", "add", "discard",
                 "intersection_update", "difference_update", "symmetric_difference_update"):
        assert name not in strat.SAFE_METHODS


@pytest.mark.parametrize("expr", [
    "st.just([3, 1, 2]).map(lambda xs: sorted(xs))",
    "st.just([1, 2]).map(lambda xs: xs + [0])",
])
def test_non_mutating_list_operations_still_work(expr: str) -> None:
    validate_expr(expr)
    assert draw_values(expr, examples=5)


# --- fix 4: filter keyword condition ------------------------------------------


def test_filter_keyword_condition_is_charged() -> None:
    expr = "st.integers().filter(condition=lambda x: len([0 for _ in range(10000)]) < 0)"
    payload = run_child("draw", expr)
    assert "Unsatisfiable filter" in payload["detail"], payload
    assert payload["elapsed"] < 10.0, payload


# --- fix 5: permutations weight from materialized values ----------------------


def test_permutations_generator_weight_uses_materialized_values() -> None:
    strategy = _eval_override("st.permutations(x for x in ['ab', 'cd'])")
    assert strategy.min_weight == strategy.max_weight == 6


def test_large_permutation_generator_rejected_at_eval() -> None:
    expr = "st.lists(st.permutations('a'*100 for _ in range(500)), min_size=100, max_size=100)"
    payload = run_child("eval", expr)
    assert payload["result"] == "StrategyError", payload
    assert payload["elapsed"] < 10.0, payload


# --- fix 6: strategies must be pure functions of the choice sequence ---------

_REPRO_OLD = "def f(x):\n    return x\n"
_REPRO_NEW = "def f(x):\n    return x + 1 if x == 1 else x\n"


def _repro_run(expr: str):
    pair = make_pair(_REPRO_OLD, _REPRO_NEW, "f")
    built = build_plan(pair, {"x": expr})
    if isinstance(built, StrategyPlan):
        plan = built
    else:
        assert isinstance(built, NoStrategy)
        plan = StrategyPlan(info=Strategy(source="override", expr=expr))

        def build() -> SearchStrategy:
            return _eval_override(expr)

        object.__setattr__(plan, "_builder", build)

    def old(x):
        return x

    def new(x):
        return x + 1 if x == 1 else x

    workers = tuple(FakeWorker({(MODULE, "f"): fn}) for fn in (old, new, old))
    result = run_function(
        pair, plan, *workers,
        cfg(self_check_inputs=5, max_examples=30), 1729, PURITY,
    )
    return built, result


@pytest.mark.parametrize("expr", [
    "st.integers(0, 100).map(lambda x, g=(i for i in range(1)): (x == 89 and len(list(g))) or 0)",
    "st.tuples(st.integers(0, 100), st.just((i for i in range(1)))).map("
    "lambda t: (t[0] == 89 and len(list(t[1]))) or 0)",
])
def test_generator_repros_are_no_strategy_not_nondeterministic(expr: str) -> None:
    built, result = _repro_run(expr)
    assert isinstance(built, NoStrategy)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.NO_STRATEGY
    assert result.reason != Reason.NONDETERMINISTIC
    assert result.inputs_run == 0


@pytest.mark.parametrize("expr", [
    "st.just((i for i in range(1)))",
    "st.sampled_from([(i for i in range(1))])",
])
def test_iterator_values_rejected_at_eval(expr: str) -> None:
    with pytest.raises(StrategyError):
        _eval_override(expr)


def test_map_returning_iterator_rejected() -> None:
    with pytest.raises(StrategyError):
        validate_expr("st.text().map(lambda s: iter(s))")


@pytest.mark.parametrize("expr,expected", [
    ('st.just(["a", "b"]).map(lambda xs: "".join(x for x in xs))', "ab"),
    ("st.just([3, 1, 2]).map(lambda xs: sorted(x for x in xs))", [1, 2, 3]),
])
def test_immediate_consumer_generators_still_work(expr: str, expected) -> None:
    values = draw_values(expr, examples=3)
    assert values
    assert all(value == expected for value in values)


def test_permutations_generator_consumer_still_draws() -> None:
    values = draw_values("st.permutations(x for x in ['ab', 'cd'])", examples=3)
    assert values
    assert all(set(value) <= {"ab", "cd"} for value in values)


def test_genuine_divergence_with_legit_strategy_still_reported() -> None:
    pair = make_pair(_REPRO_OLD, _REPRO_NEW, "f")
    plan = build_plan(pair, {"x": "st.integers(0, 100)"})
    assert isinstance(plan, StrategyPlan), getattr(plan, "detail", None)

    def old(x):
        return x

    def new(x):
        return x + 1 if x == 1 else x

    workers = tuple(FakeWorker({(MODULE, "f"): fn}) for fn in (old, new, old))
    result = run_function(
        pair, plan, *workers,
        cfg(self_check_inputs=5, max_examples=200), 1729, PURITY,
    )
    assert result.verdict == Verdict.DIVERGENCE
    assert result.reason is None


# --- fix 7: values are plain data; text conversion sees plain data only ---

@pytest.mark.parametrize("expr", [
    'st.integers(0, 100).map(lambda x: 1 if str((i for i in range(1)))[-3] in "01234567" else 0)',
    'st.integers(0, 100).map(lambda x: 1 if f"{(i for i in range(1))}"[-3] in "01234567" else 0)',
    'st.integers(0, 100).map(lambda x: 1 if str(object=(i for i in range(1)))[-3] in "01234567" else 0)',
])
def test_identity_text_repros_are_no_strategy_not_nondeterministic(expr: str) -> None:
    built, result = _repro_run(expr)
    assert isinstance(built, StrategyPlan)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.NO_STRATEGY
    assert result.reason != Reason.NONDETERMINISTIC


@pytest.mark.parametrize("expr", [
    "st.just(str((i for i in range(1))))",
    'st.just(f"{(i for i in range(1))}")',
])
def test_str_and_fstring_of_generator_rejected_at_eval(expr: str) -> None:
    validate_expr(expr)
    with pytest.raises(StrategyError, match="only plain data can be turned into text"):
        _eval_override(expr)


@pytest.mark.parametrize("expr", [
    "st.builds(str, st.just(lambda x: x))",
    "st.just(lambda x: x)",
    "st.just(len)",
    "st.just(st.integers())",
    "st.just(int)",
])
def test_non_plain_strategy_values_rejected_at_eval(expr: str) -> None:
    with pytest.raises(StrategyError, match="strategy values must be plain data"):
        _eval_override(expr)


@pytest.mark.parametrize("expr", [
    "st.integers().map(lambda x: str(object=(i for i in range(1))))",
    "st.integers(0, 3).map(lambda x: (i for i in range(x)))",
])
def test_non_plain_values_rejected_at_draw(expr: str) -> None:
    validate_expr(expr)
    with pytest.raises(StrategyError):
        draw_values(expr, examples=5)


@pytest.mark.parametrize("expr", [
    'st.text().map("".join)',
    'st.lists(st.text()).map(lambda s: str.join(",", s))',
    'st.text().map(lambda s: dict.fromkeys(s))',
    "st.text().map(lambda s: s.strip)",
])
def test_unbound_or_bare_methods_rejected_at_validate(expr: str) -> None:
    with pytest.raises(StrategyError):
        validate_expr(expr)


def test_map_str_builtin_wrapper_matches_lambda() -> None:
    via_builtin = draw_values("st.integers(0, 9).map(str)", examples=20)
    via_lambda = draw_values("st.integers(0, 9).map(lambda x: str(x))", examples=20)
    assert via_builtin == via_lambda
    assert all(isinstance(value, str) for value in via_builtin)


@pytest.mark.parametrize("expr", [
    'st.builds(lambda a, b: f"{a}.{b}", st.integers(0, 9), st.integers(0, 9))',
    "st.dates().map(lambda d: d.isoformat())",
    'st.lists(st.text(max_size=5), max_size=5).map(lambda xs: ",".join(xs))',
    "st.sets(st.integers()).map(lambda s: sorted(s))",
    'st.sets(st.text(max_size=3)).map(lambda s: ",".join(sorted(s)))',
    "st.lists(st.integers()).map(sorted)",
    "st.text().map(lambda s: s.strip())",
    "st.dates()",
    "st.decimals(0, 10, places=2)",
    "st.fractions(1, 3)",
])
def test_text_and_set_legit_expressions_still_draw(expr: str) -> None:
    validate_expr(expr)
    values = draw_values(expr, examples=10)
    assert len(values) == 10


def test_all_fuzz_legit_expressions_eval_and_draw() -> None:
    from tools.validator_fuzz import LEGIT

    for expr in LEGIT:
        validate_expr(expr)
        assert draw_values(expr, examples=5), expr


_HASHSEED_CHILD = r"""
import json, sys
import seam_diff.strategy as strat
from hypothesis import HealthCheck, Phase, given, seed as hyp_seed, settings

expr = sys.argv[1]
values = []
status = "ok"
detail = ""
try:
    strategy = strat._eval_override(expr)

    @hyp_seed(7)
    @given(value=strategy)
    @settings(max_examples=50, database=None, deadline=None,
              phases=[Phase.generate], suppress_health_check=list(HealthCheck))
    def prop(value):
        values.append(value)

    prop()
except BaseException as exc:
    status = type(exc).__name__
    detail = str(exc)[:300]
print(json.dumps({"status": status, "detail": detail, "values": values}))
"""


def _run_hashseed(expr: str, hashseed: str) -> dict:
    env = _env()
    env["PYTHONHASHSEED"] = hashseed
    proc = subprocess.run(
        [sys.executable, "-c", _HASHSEED_CHILD, expr],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(ROOT),
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("expr", [
    'st.sets(st.text(max_size=3)).map(lambda s: ",".join(sorted(s)))',
    'st.text(max_size=10).map(lambda s: "".join(sorted(set(s))))',
])
def test_legit_strategy_draws_identical_across_hash_seeds(expr: str) -> None:
    first = _run_hashseed(expr, "1")
    second = _run_hashseed(expr, "2")
    assert first["status"] == second["status"] == "ok", (first, second)
    assert first["values"]
    assert first["values"] == second["values"]


# --- fix 8: sets observed by sandbox code hold value-hashed plain data ---

_SET_NAN_REPROS = [
    "st.integers(0, 100).map(lambda x: list({(float('nan'), 0), (float('nan'), 1)})[0][1])",
    "st.integers(0, 100).map(lambda x: list({(1j * float('nan'), 0), (1j * float('nan'), 1)})[0][1])",
    "st.integers(0, 100).map(lambda x: sorted({(float('nan'), 0), (float('nan'), 1)}, key=lambda t: 0)[0][1])",
    "st.integers(0, 100).map(lambda x: min({(float('nan'), 0), (float('nan'), 1)}, key=lambda t: 0)[1])",
    "st.integers(0, 100).map(lambda x: dict({(float('nan'), 0), (float('nan'), 1)}))",
    "st.integers(0, 100).map(lambda x: [v for _, v in {(st.just(1), 0), (st.just(2), 1)}][0])",
    "st.integers(0, 100).map(lambda x: [v for _, v in {(int, 0), (str, 1), (float, 2), (bool, 3)}][0])",
    "st.sets(st.floats()).map(lambda s: [str(v) for v in s])",
    "st.sets(st.floats()).map(str)",
]


@pytest.mark.parametrize("expr", _SET_NAN_REPROS)
def test_set_nan_repros_raise_strategy_error(expr: str) -> None:
    validate_expr(expr)
    strategy = _eval_override(expr)
    with pytest.raises(StrategyError, match="set elements must be plain data and not NaN"):
        draw_values(expr, examples=50)
    assert isinstance(strategy, SearchStrategy)


def test_repr_set_repro_raises_strategy_error() -> None:
    expr = "st.sets(st.floats()).map(lambda s: [repr(v) for v in s])"
    with pytest.raises(StrategyError):
        validate_expr(expr)


@pytest.mark.parametrize("expr", [
    "st.just(float('nan')).map(lambda f: set([f]))",
    "st.just(float('nan')).map(lambda f: frozenset([f]))",
    "st.just(float('nan')).map(lambda f: {x for x in [f]})",
    "st.just(float('nan')).map(lambda f: {1}.union([f]))",
    "st.just(float('nan')).map(lambda f: {1}.symmetric_difference([f]))",
    "st.just(float('nan')).map(lambda f: {1}.copy().union([f]))",
    "st.just(float('nan')).map(lambda f: {1} | {f})",
])
def test_set_construction_rejects_nan_elements(expr: str) -> None:
    validate_expr(expr)
    with pytest.raises(StrategyError, match="set elements must be plain data and not NaN"):
        draw_values(expr, examples=5)


def test_set_nan_repro_is_no_strategy_not_nondeterministic() -> None:
    expr = "st.integers(0, 100).map(lambda x: list({(float('nan'), 0), (float('nan'), 1)})[0][1])"
    built, result = _repro_run(expr)
    assert isinstance(built, StrategyPlan)
    assert result.verdict == Verdict.UNVERIFIABLE
    assert result.reason == Reason.NO_STRATEGY
    assert result.reason != Reason.NONDETERMINISTIC


def test_drawn_set_with_nan_without_map_still_draws() -> None:
    values = draw_values("st.sets(st.floats())", examples=30)
    assert len(values) == 30
    assert any(any(isinstance(v, float) and v != v for v in s) for s in values)


@pytest.mark.parametrize("expr", [
    "st.sets(st.integers()).map(lambda s: sorted(s))",
    'st.frozensets(st.text(max_size=3)).map(lambda s: ",".join(sorted(s)))',
    "st.integers().map(lambda x: {1, 2, 3})",
])
def test_legit_sets_still_draw(expr: str) -> None:
    validate_expr(expr)
    assert len(draw_values(expr, examples=5)) == 5


# --- non-blocking fixes: builtin type wrappers, value-hashed types, dict views ---


@pytest.mark.parametrize("expr,expected_type", [
    ("st.from_type(int)", int),
    ("st.from_type(str)", str),
    ("st.from_type(list[int])", list),
    ('st.builds(int, st.text(alphabet="0123456789", min_size=1))', int),
])
def test_builtin_wrappers_work_as_types(expr: str, expected_type: type) -> None:
    validate_expr(expr)
    values = draw_values(expr, examples=5)
    assert len(values) == 5
    assert all(isinstance(value, expected_type) for value in values)


def test_uuid_and_ip_addresses_are_plain_data() -> None:
    uuids = draw_values("st.uuids()", examples=5)
    assert len(uuids) == 5
    assert all(isinstance(value, uuid.UUID) for value in uuids)
    addresses = draw_values("st.ip_addresses()", examples=5)
    assert len(addresses) == 5
    assert all(isinstance(value, (ipaddress.IPv4Address, ipaddress.IPv6Address))
               for value in addresses)


def test_slices_removed_from_allowlist() -> None:
    with pytest.raises(StrategyError):
        validate_expr("st.slices(10)")


def test_dict_views_accepted_as_plain_data() -> None:
    expr = (
        "st.dictionaries(st.text(max_size=2), st.integers(0, 5), max_size=3)"
        ".map(lambda d: [(k, v) for k, v in d.items()])"
    )
    validate_expr(expr)
    values = draw_values(expr, examples=10)
    assert len(values) == 10
    assert all(
        isinstance(value, list)
        and all(isinstance(pair, tuple) and len(pair) == 2 for pair in value)
        for value in values
    )
    for method in ("keys", "values"):
        view_expr = (
            "st.dictionaries(st.text(max_size=2), st.integers(0, 5), max_size=3)"
            f".map(lambda d: list(d.{method}()))"
        )
        validate_expr(view_expr)
        assert len(draw_values(view_expr, examples=5)) == 5


# --- fix 9: builtin type references are inert; only st.* type args resolve them ---

_GENERIC_ALIAS_REPROS = [
    "st.sets(st.floats(allow_nan=True), min_size=5, max_size=15).map(list[float])",
    'st.floats().map(lambda _: list[float](set[float]([float("nan"), 1.0])))',
    "st.integers().map(lambda _: [x is x for x in set[int]([st.integers(), st.text()])])",
    "st.integers().map(lambda _: [len(list[int](range(10000))) for _ in range(500)])",
    "st.integers().map(lambda _: len(dict[int, int].fromkeys(range(100), 1)))",
]


@pytest.mark.parametrize("expr", _GENERIC_ALIAS_REPROS)
def test_generic_alias_repros_raise_strategy_error(expr: str) -> None:
    with pytest.raises(StrategyError):
        validate_expr(expr)
    with pytest.raises(StrategyError):
        _eval_override(expr)


def test_builtin_type_ref_is_inert() -> None:
    ref = strat._EVAL_GLOBALS["list"][int]
    assert not callable(ref)
    assert not hasattr(ref, "fromkeys")
    assert not hasattr(ref, "append")


@pytest.mark.parametrize("expr,expected_type", [
    ("st.from_type(int)", int),
    ("st.from_type(list[int])", list),
    ("st.from_type(dict[str, list[int]])", dict),
    ("st.from_type(tuple[int, str])", tuple),
    ("st.from_type(int | str)", (int, str)),
    ("st.from_type(list[int] | None)", (list, type(None))),
])
def test_type_refs_and_unions_still_draw(expr: str, expected_type) -> None:
    validate_expr(expr)
    values = draw_values(expr, examples=10)
    assert len(values) == 10
    assert all(isinstance(value, expected_type) for value in values)


@pytest.mark.parametrize("expr,expected_type", [
    ("st.lists(st.integers()).map(sorted)", list),
    ("st.sets(st.integers()).map(lambda s: sorted(s))", list),
    ("st.sets(st.floats())", set),
])
def test_sorted_and_set_legit_strategies_still_draw(expr: str, expected_type: type) -> None:
    validate_expr(expr)
    values = draw_values(expr, examples=10)
    assert len(values) == 10
    assert all(isinstance(value, expected_type) for value in values)


def test_comp_checks_observable_sets_on_iterable() -> None:
    with pytest.raises(StrategyError, match="set elements must be plain data and not NaN"):
        strat._comp("list", {float("nan")}, None, lambda value: value)

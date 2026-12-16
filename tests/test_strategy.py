"""Strategy plans from the base signature. See docs/CONTRACTS.md section 5."""
from __future__ import annotations

import dataclasses

import pytest
from hypothesis import HealthCheck, find, given, settings
from hypothesis import seed as hyp_seed
from hypothesis.strategies import SearchStrategy

from seam_diff.model import FunctionPair, Span
from seam_diff.strategy import (
    OMIT,
    CallArgs,
    NoStrategy,
    StrategyError,
    StrategyPlan,
    _eval_override,
    build_plan,
    validate_expr,
)


def make_pair(old_src: str, qualname: str = "f") -> FunctionPair:
    lines = old_src.count("\n") + 1
    return FunctionPair(
        id=f"fx.py::{qualname}", path="fx.py", old_path="fx.py", qualname=qualname,
        old_src=old_src, new_src=old_src, old_span=Span(1, lines), new_span=Span(1, lines),
        status="modified", signature_compat="same", callable_kind="function", complexity=1,
    )


def draw(plan: StrategyPlan, count: int = 40, seed: int = 1234) -> list[CallArgs]:
    seen: list[CallArgs] = []

    @hyp_seed(seed)
    @given(ca=plan.hypothesis())
    @settings(max_examples=count, database=None, deadline=None,
              suppress_health_check=list(HealthCheck))
    def collect(ca: CallArgs) -> None:
        seen.append(ca)

    collect()
    return seen


def is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


ANNOTATION_CASES = [
    ("def f(x: int):\n    ...", lambda v: is_int(v)),
    ("def f(x: str):\n    ...", lambda v: isinstance(v, str) and len(v) <= 40),
    ("def f(x: bytes):\n    ...", lambda v: isinstance(v, bytes)),
    ("def f(x: list[int]):\n    ...",
     lambda v: isinstance(v, list) and len(v) <= 20 and all(is_int(i) for i in v)),
    ("def f(x: dict[str, int]):\n    ...",
     lambda v: isinstance(v, dict) and len(v) <= 20
     and all(isinstance(k, str) and is_int(i) for k, i in v.items())),
    ("from typing import Optional\n\ndef f(x: Optional[int]):\n    ...",
     lambda v: v is None or is_int(v)),
    ("def f(x: int | None):\n    ...", lambda v: v is None or is_int(v)),
    ("def f(x: int | str):\n    ...", lambda v: is_int(v) or isinstance(v, str)),
    ("def f(x: tuple[int, str]):\n    ...",
     lambda v: isinstance(v, tuple) and len(v) == 2 and is_int(v[0]) and isinstance(v[1], str)),
    ("def f(x: tuple[int, ...]):\n    ...",
     lambda v: isinstance(v, tuple) and all(is_int(i) for i in v)),
    ("def f(x: set[int]):\n    ...",
     lambda v: isinstance(v, set) and all(is_int(i) for i in v)),
    ("from typing import Literal\n\ndef f(x: Literal['a', 'b']):\n    ...",
     lambda v: v in ("a", "b")),
    ("def f(x: 'str'):\n    ...", lambda v: isinstance(v, str)),
    ("def f(x: typing.Optional[int]):\n    ...", lambda v: v is None or is_int(v)),
    ("def f(x: t.Dict[str, int]):\n    ...",
     lambda v: isinstance(v, dict) and all(isinstance(k, str) and is_int(i) for k, i in v.items())),
]


@pytest.mark.parametrize("src,check", ANNOTATION_CASES)
def test_annotation_builds_a_plan(src, check):
    result = build_plan(make_pair(src), {})
    assert isinstance(result, StrategyPlan), result.detail
    assert not isinstance(result, NoStrategy)
    examples = draw(result, 30)
    assert examples
    for ca in examples:
        assert isinstance(ca, CallArgs)
        assert ca.kwargs == {}
        assert len(ca.args) == 1
        assert check(ca.args[0]), ca.args[0]


def test_unannotated_param_gives_no_strategy():
    result = build_plan(make_pair("def f(x):\n    return x"), {})
    assert isinstance(result, NoStrategy)
    assert "no annotation" in result.detail


def test_unsupported_annotation_gives_no_strategy():
    result = build_plan(make_pair("def f(x: Widget):\n    return x"), {})
    assert isinstance(result, NoStrategy)


def test_missing_base_source_gives_no_strategy():
    pair = dataclasses.replace(make_pair("def f(x: int):\n    ..."), old_src=None)
    result = build_plan(pair, {})
    assert isinstance(result, NoStrategy)


def test_override_wins_over_annotation():
    src = "def f(s: str):\n    return s"
    expr = "st.text(alphabet='ab -', max_size=12)"
    result = build_plan(make_pair(src), {"s": expr})
    assert isinstance(result, StrategyPlan)
    assert result.info.source == "override"
    assert result.info.expr == f"s={expr}"
    for ca in draw(result, 40):
        (s,) = ca.args
        assert len(s) <= 12
        assert set(s) <= set("ab -")


def test_mixed_source_when_some_params_overridden():
    src = "def f(s: str, n: int):\n    return s * n"
    result = build_plan(make_pair(src), {"n": "st.integers(0, 4)"})
    assert isinstance(result, StrategyPlan)
    assert result.info.source == "mixed"
    assert result.info.expr == "s=st.text(max_size=40), n=st.integers(0, 4)"


def test_defaulted_param_is_sometimes_omitted():
    src = "def f(x: int = 5):\n    return x"
    result = build_plan(make_pair(src), {})
    assert isinstance(result, StrategyPlan)
    sizes = {len(ca.args) for ca in draw(result, 80)}
    assert sizes == {0, 1}


def test_positional_after_omitted_is_passed_by_keyword():
    src = "def f(a: int, b: int = 2, c: int = 3):\n    return a + b + c"
    result = build_plan(make_pair(src), {})
    assert isinstance(result, StrategyPlan)
    examples = draw(result, 120)
    by_keyword = [ca for ca in examples if len(ca.args) == 1 and "c" in ca.kwargs]
    assert by_keyword, "expected c to move to kwargs once b is omitted"
    for ca in examples:
        if len(ca.args) == 1:
            assert "b" not in ca.kwargs


def test_keyword_only_params_go_to_kwargs():
    src = "def f(a: int, *, k: str = 'x'):\n    return (a, k)"
    result = build_plan(make_pair(src), {})
    assert isinstance(result, StrategyPlan)
    strategy = result.hypothesis()
    with_k = find(strategy, lambda ca: "k" in ca.kwargs)
    assert len(with_k.args) == 1
    assert isinstance(with_k.kwargs["k"], str)
    without_k = find(strategy, lambda ca: "k" not in ca.kwargs)
    assert without_k.kwargs == {}
    assert len(without_k.args) == 1
    for ca in draw(result, 40):
        assert len(ca.args) == 1
        assert set(ca.kwargs) <= {"k"}


def test_vararg_and_kwarg_are_not_generated():
    src = "def f(x: int, *rest: int, **more: int):\n    return x"
    result = build_plan(make_pair(src), {})
    assert isinstance(result, StrategyPlan)
    assert "rest" not in result.info.expr and "more" not in result.info.expr
    for ca in draw(result, 20):
        assert len(ca.args) == 1 and ca.kwargs == {}


def test_staticmethod_qualname_builds_plan():
    src = "class C:\n    @staticmethod\n    def m(x: int):\n        return x\n"
    result = build_plan(make_pair(src, "C.m"), {})
    assert isinstance(result, StrategyPlan)
    for ca in draw(result, 20):
        assert len(ca.args) == 1 and is_int(ca.args[0])


def test_dedented_method_snippet_resolves_without_its_class():
    src = "@staticmethod\ndef m(x: int):\n    return x\n"
    assert isinstance(build_plan(make_pair(src, "C.m"), {}), StrategyPlan)


def test_present_class_without_the_method_does_not_fall_back():
    src = "class C:\n    def other(self):\n        pass\ndef m(x: int):\n    return x\n"
    assert isinstance(build_plan(make_pair(src, "C.m"), {}), NoStrategy)


def test_method_with_unannotated_self_gives_no_strategy():
    src = "class C:\n    def m(self, x: int):\n        return x\n"
    result = build_plan(make_pair(src, "C.m"), {})
    assert isinstance(result, NoStrategy)


def test_override_must_be_a_strategy():
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": "3"})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "__import__('os')",
    "st.__class__",
    "open('x')",
    "().__class__",
    "eval('1')",
    "st.integers if True else st.integers()",
    "[x for x in open('f')]",
    "st.integers() + st.integers() if 1 else st.integers()",
])
def test_validate_expr_rejects(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)


@pytest.mark.parametrize("expr", [
    "st.text(alphabet='ab -', max_size=12)",
    "st.lists(st.integers(), max_size=5).map(lambda xs: sorted(xs))",
    "st.integers(0, 10) | st.none()",
    "st.sampled_from([1, 2, 3])",
    "st.integers(min_value=len('ab'), max_value=abs(-9))",
    "st.dictionaries(st.text(max_size=3), st.booleans(), max_size=min(4, 2 + 2))",
])
def test_validate_expr_accepts(expr):
    validate_expr(expr)


def test_override_with_map_lambda_produces_sorted_lists():
    src = "def f(xs):\n    return xs"
    result = build_plan(make_pair(src), {"xs": "st.lists(st.integers(), max_size=5).map(lambda xs: sorted(xs))"})
    assert isinstance(result, StrategyPlan)
    for ca in draw(result, 40):
        (xs,) = ca.args
        assert list(xs) == sorted(xs)
        assert len(xs) <= 5


def test_plan_is_repeatable():
    src = "def f(x: int, y: str = 's'):\n    return x"
    result = build_plan(make_pair(src), {})
    first = draw(result, 30)
    second = draw(result, 30)
    assert first == second


def test_omit_repr_and_plan_info_fields():
    assert repr(OMIT) == "OMIT"
    result = build_plan(make_pair("def f(x: int):\n    ..."), {})
    assert result.info.rounds == 0
    assert result.info.model is None


@pytest.mark.parametrize("expr", [
    "st.just(st._internal.strategies.sys.modules.get('os').getcwd())",
    "[1 for st.__doc__ in ['x']]",
    "[1 for st.foo in [1]]",
    "st.integers() @ 1",
    "st.integers().gi_frame",
    "st.integers().f_back",
    "st.integers().mro",
    "st.integers().subclasses",
    "st.integers().cr_frame",
    "st.integers().tb_next",
    "st.integers().ag_frame",
    "st.integers().f_globals",
    "st.integers().f_code",
    "st._internal",
    "st.sys",
    "st.foo",
    "[1 for x.y in [[1]]]",
    "[1 for (st.foo, x) in [[1, 2]]]",
    "st.sampled_from([x async for x in st.just([1])])",
])
def test_validate_expr_rejects_escape_hatches(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.integers(0, 5).filter(lambda x: x > 0 and x < 4)",
    "st.sampled_from([x for x in [0, 1, 2] if x >= 0 and x != 2])",
    "st.sampled_from([x + y for x, y in [(1, 2), (3, 4)]])",
    "st.sampled_from([a + b for [a, b] in [[1, 2]]])",
    "st.sampled_from([a + b for (a, [b, c]) in [[1, [2, 3]]]])",
])
def test_validate_expr_accepts_boolean_and_safe_comprehension_targets(expr):
    validate_expr(expr)


def test_filter_with_boolean_operator_draws_values():
    src = "def f(x: int):\n    return x"
    expr = "st.integers(0, 5).filter(lambda x: x > 0 and x < 4)"
    result = build_plan(make_pair(src), {"x": expr})
    assert isinstance(result, StrategyPlan)
    values = {ca.args[0] for ca in draw(result, 40)}
    assert values <= {1, 2, 3}
    assert values


def test_st_namespace_exposes_only_public_names():
    import hypothesis.strategies as st
    import seam_diff.strategy as strategy_mod

    namespace = strategy_mod._EVAL_GLOBALS["st"]
    assert not hasattr(namespace, "_internal")
    assert not hasattr(namespace, "sys")
    assert not hasattr(namespace, "strategies")
    for name in ("integers", "text", "just", "sampled_from", "builds", "from_type"):
        assert hasattr(namespace, name)
    for name in ("composite", "data", "register_type_strategy", "random_module", "runner",
                 "shared", "SearchStrategy", "DataObject", "DrawFn"):
        assert not hasattr(namespace, name)
    exposed = {name for name in dir(namespace) if not name.startswith("_")}
    assert exposed <= set(st.__all__)


@pytest.mark.parametrize("src", [
    "from typing import Literal\n\ndef f(x: Literal[-1, 0, 2]):\n    ...",
    "import typing\n\ndef f(x: typing.Literal[-5, 1]):\n    ...",
    "def f(x: 'Literal[-2, 3]'):\n    ...",
])
def test_literal_with_negative_numbers_builds_plan(src):
    result = build_plan(make_pair(src), {})
    assert isinstance(result, StrategyPlan), result.detail
    values = {ca.args[0] for ca in draw(result, 80)}
    assert values
    assert values <= {-5, -2, -1, 0, 1, 2, 3}
    assert all(is_int(v) for v in values)


def test_literal_negative_values_are_all_drawn():
    src = "from typing import Literal\n\ndef f(x: Literal[-1, 0, 2]):\n    ..."
    result = build_plan(make_pair(src), {})
    assert isinstance(result, StrategyPlan), result.detail
    values = {ca.args[0] for ca in draw(result, 80)}
    assert values == {-1, 0, 2}


def test_positional_only_defaults_are_never_passed_as_keywords():
    def f(a=1, b=2, /):
        return (a, b)

    src = "def f(a: int = 1, b: int = 2, /):\n    return (a, b)"
    result = build_plan(make_pair(src), {})
    assert isinstance(result, StrategyPlan), result.detail
    examples = draw(result, 120)
    assert {len(ca.args) for ca in examples} == {0, 1, 2}
    for ca in examples:
        assert ca.kwargs == {}
        assert len(ca.args) <= 2
        assert f(*ca.args, **ca.kwargs) == tuple(ca.args) + (1, 2)[len(ca.args):]


def test_positional_only_mixed_with_positional_or_keyword():
    def f(a=1, b=2, /, c=3):
        return (a, b, c)

    src = "def f(a: int = 1, b: int = 2, /, c: int = 3):\n    return (a, b, c)"
    result = build_plan(make_pair(src), {})
    assert isinstance(result, StrategyPlan), result.detail
    examples = draw(result, 150)
    assert examples
    for ca in examples:
        assert "a" not in ca.kwargs and "b" not in ca.kwargs
        assert set(ca.kwargs) <= {"c"}
        assert len(ca.args) <= 3
        if "c" in ca.kwargs:
            assert len(ca.args) <= 2
        f(*ca.args, **ca.kwargs)
    assert any("c" in ca.kwargs for ca in examples)


def test_required_positional_only_always_passed_positionally():
    def f(a, b=2, /):
        return (a, b)

    src = "def f(a: int, b: int = 2, /):\n    return (a, b)"
    result = build_plan(make_pair(src), {})
    assert isinstance(result, StrategyPlan), result.detail
    examples = draw(result, 80)
    assert examples
    for ca in examples:
        assert ca.kwargs == {}
        assert 1 <= len(ca.args) <= 2
        assert is_int(ca.args[0])
        f(*ca.args, **ca.kwargs)


def test_int_literals_from_both_sides_are_drawn():
    import dataclasses

    old = "def f(x: int) -> int:\n    return 1 if x >= 80 else 0\n"
    pair = dataclasses.replace(make_pair(old), new_src="def f(x: int) -> int:\n    return 1 if x > -5 else 0\n")
    plan = build_plan(pair, {})
    assert isinstance(plan, StrategyPlan)
    drawn = {ca.args[0] for ca in draw(plan, 200)}
    assert {79, 80, 81, -6, -5, -4} <= drawn


def test_str_and_float_literals_are_drawn():
    src = "def f(s: str, y: float) -> bool:\n    return s == 'ab' and y < 2.5\n"
    plan = build_plan(make_pair(src), {})
    drawn = draw(plan, 300)
    assert "ab" in {ca.args[0] for ca in drawn}
    assert 2.5 in {ca.args[1] for ca in drawn}


def test_overrides_are_not_mixed_with_literals():
    plan = build_plan(make_pair("def f(x: int):\n    return x > 1000\n"), {"x": "st.integers(0, 3)"})
    assert plan.info.expr == "x=st.integers(0, 3)"
    assert all(0 <= ca.args[0] <= 3 for ca in draw(plan, 50))


def test_constant_strategy_text_is_deterministic():
    src = "def f(x: int):\n    return x in (7, 3, 300)\n"
    assert build_plan(make_pair(src), {}).info.expr == build_plan(make_pair(src), {}).info.expr


def test_huge_literals_are_skipped_not_crashing():
    for literal in ("9" * 310, "0x" + "f" * 3600):
        plan = build_plan(make_pair(f"def f(x: int) -> bool:\n    return x > {literal} or x == 7\n"), {})
        assert isinstance(plan, StrategyPlan)
        assert "[6, 7, 8]" in plan.info.expr


def test_docstrings_and_annotations_are_not_mined():
    src = 'def f(s: "str") -> "str":\n    """Short docstring."""\n    return s + "!"\n'
    plan = build_plan(make_pair(src), {})
    assert "Short docstring" not in plan.info.expr
    assert "'str'" not in plan.info.expr
    assert "'!'" in plan.info.expr


@pytest.mark.parametrize("expr", [
    "(x for x in []).gi_frame",
    "(lambda: 0).__code__",
    "st.integers().map(lambda x: x.gi_frame)",
    "\"\".join.__self__",
    "datetime.now()",
    "date.today()",
    "\"{0.__class__}\".format(1)",
    "st.__dict__",
    "(1).__class__",
    "st.integers().map(lambda x: x._private)",
    "().__class__.__bases__",
    "f\"{x.__class__}\"",
    "f\"{x.gi_frame}\"",
    "st.integers().map(lambda x: f\"{x:{x.__class__}}\")",
    "st.datetimes().map(lambda d: d.astimezone())",
    "st.datetimes().map(lambda d: d.timestamp())",
    "st.dates().map(lambda d: d.strftime('%c'))",
    "st.dates().map(lambda d: d.strftime('%x'))",
    "st.dates().map(lambda d: d.ctime())",
    "st.datetimes().map(lambda d: d.strptime('2020', '%Y'))",
])
def test_validate_expr_rejects_unsafe_attributes_and_datetime_clocks(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)


@pytest.mark.parametrize("expr", [
    "st.dates().map(lambda d: d.isoformat())",
    "st.integers(0, 9).flatmap(lambda k: st.just('a') if k < 8 else st.just('b'))",
    "st.builds(lambda a, b: f'{a}.{b}', st.integers(0, 9), st.integers(0, 9))",
    "st.lists(st.integers(), min_size=1).map(lambda xs: xs[0])",
    "st.text().map(lambda s: s.strip().lower())",
])
def test_validate_expr_accepts_and_builds_phase2_syntax(expr):
    validate_expr(expr)
    result = build_plan(make_pair("def f(x):\n    return x"), {"x": expr})
    assert isinstance(result, StrategyPlan), result.detail
    assert draw(result, 20)


def test_safe_methods_is_public_and_excludes_clock_and_format():
    import seam_diff.strategy as strategy_mod

    assert isinstance(strategy_mod.SAFE_METHODS, frozenset)
    assert {"isoformat", "join", "upper", "strip", "lower"} <= strategy_mod.SAFE_METHODS
    assert not ({"format", "format_map", "today", "now", "utcnow", "fromtimestamp",
                 "utcfromtimestamp", "astimezone", "timestamp", "strftime", "strptime",
                 "ctime"} & strategy_mod.SAFE_METHODS)
    assert not any(name.startswith("_") for name in strategy_mod.SAFE_METHODS)
    assert "gi_frame" not in strategy_mod.SAFE_METHODS


def test_eval_namespace_exposes_datetime_callables():
    import datetime

    import seam_diff.strategy as strategy_mod

    assert strategy_mod._EVAL_GLOBALS["date"] is datetime.date
    assert strategy_mod._EVAL_GLOBALS["time"] is datetime.time
    assert strategy_mod._EVAL_GLOBALS["datetime"] is datetime.datetime
    assert strategy_mod._EVAL_GLOBALS["timedelta"] is datetime.timedelta

# --- widened validator fixes (wave 4) ---------------------------------------

@pytest.mark.parametrize("expr", [
    "st.integers().example()",
    "st.just(1).example()",
])
def test_validate_expr_rejects_example(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.register_type_strategy(int, st.just(999)) or st.integers()",
    "st.register_type_strategy(int, st.just(999))",
    "st.random_module()",
    "st.runner()",
    "st.data()",
    "st.shared(st.integers())",
    "st.SearchStrategy",
    "st.DataObject",
    "st.DrawFn",
    "st.composite",
    "st.composite(lambda draw: draw(st.integers()))",
    "st.integers().example",
    "st.iterables(st.integers())",
])
def test_validate_expr_rejects_unlisted_st_names(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


def test_rejected_register_type_strategy_does_not_poison_from_type():
    expr = "st.register_type_strategy(int, st.just(999)) or st.integers()"
    with pytest.raises(StrategyError):
        validate_expr(expr)
    plan = build_plan(make_pair("def f(x: int):\n    ..."), {})
    values = {ca.args[0] for ca in draw(plan, 40)}
    assert len(values) > 1


@pytest.mark.parametrize("expr", [
    "+" * 1500 + "1",
    "1 if True else " * 1500 + "0",
    "+" * 600 + "1",
    "st.integers() or " * 120 + "st.integers()",
])
def test_validate_expr_rejects_deep_or_large_expressions(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)


@pytest.mark.parametrize("expr", [
    'st.just(f\'{"a":1000000}\')',
    "st.just(f'{1:10000000000}')",
    "st.just(f'{1:{len(\"ab\")}}')",
    "st.just(" + "9" * 1300 + ")",
])
def test_validate_expr_rejects_format_spec_and_huge_literal_blowups(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.just([0] * 1000000)",
    "st.just((0,) * 10001)",
    "st.just('a' * 10001)",
    "st.just(2 ** 1000000)",
])
def test_eval_rejects_runtime_resource_blowups(expr):
    validate_expr(expr)
    with pytest.raises(StrategyError):
        _eval_override(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.integers(-1000000000000, 1000000000000)",
    "st.integers(min_value=1000000001, max_value=1000000002)",
    "st.floats(min_value=-1000000000000, max_value=1000000000000)",
    "st.just(10 ** 9)",
    "st.just(2 ** 64)",
    "st.just(2 ** 65)",
    "st.just(2 ** len('ab'))",
    "st.just([0] * len('ab'))",
    "st.just([0] * 1000)",
    "st.just((0,) * 1001)",
    "st.just('a' * 1001)",
    "st.just(1000000001)",
    "st.just(-1000000001)",
    "st.builds(lambda a: f'{a:.3f}', st.floats(0, 1))",
    "st.builds(lambda a: f'{a:>10}', st.integers(0, 9))",
    "st.from_type(int)",
])
def test_validate_expr_accepts_bounded_resources(expr):
    validate_expr(expr)


@pytest.mark.parametrize("expr", [
    "st.just(([0] * 1000) * 1000)",
    "st.just((('a' * 1000) * 1000) * 1000)",
    "st.just(str(0) * (10**9))",
    "st.just(f'a' * (10**9))",
    "st.just(([0] + [0]) * (10**9))",
])
def test_eval_rejects_repetition_bypasses(expr):
    validate_expr(expr)
    with pytest.raises(StrategyError):
        _eval_override(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.just(1 << 10**9)",
    "st.just(1 >> 10**9)",
])
def test_validate_expr_rejects_shifts(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.just((2 ** 64) ** 64)",
    "st.just(((2 ** 64) ** 64) ** 64)",
    "st.just((-(2 ** 64)) ** 64)",
])
def test_eval_rejects_chained_pow(expr):
    validate_expr(expr)
    with pytest.raises(StrategyError):
        _eval_override(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.integers(min_value=len(bytes(1000000000000)))",
    "st.floats(min_value=len(bytes(1000000000000)))",
])
def test_eval_rejects_big_int_bounds_through_helpers(expr):
    validate_expr(expr)
    with pytest.raises(StrategyError):
        _eval_override(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.integers(min_value=1 << 1000000000000)",
])
def test_validate_expr_still_rejects_shift_in_bounds(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.integers(min_value=1000000000000 + 0)",
    "st.integers(1000000000000 + 0)",
    "st.just((2 ** 64) * 1000)",
])
def test_eval_accepts_small_computed_bounds_and_products(expr):
    validate_expr(expr)
    assert isinstance(_eval_override(expr), SearchStrategy)


LEGIT_EXPRESSIONS = [
    "st.dates().map(lambda d: d.isoformat())",
    "st.integers(0, 5).flatmap(lambda n: st.lists(st.integers(), min_size=n, max_size=n))",
    'st.builds(lambda a, b: f"{a}.{b}", st.integers(0, 9), st.integers(0, 9))',
    "st.lists(st.integers(), min_size=1).map(lambda xs: xs[0])",
    "st.text().map(lambda s: s.strip().lower())",
    "st.integers(min_value=-10**12, max_value=10**12)",
    "st.text(max_size=5).map(lambda s: s * 3)",
    "st.lists(st.integers(), max_size=3).map(lambda xs: xs + [0])",
    "st.tuples(st.integers(), st.integers()).map(lambda t: t[0] * t[1])",
    'st.lists(st.text(max_size=5), max_size=5).map(lambda xs: ",".join(xs))',
    'st.text().map(lambda s: s.replace(" ", "_"))',
    'st.fixed_dictionaries({"a": st.integers()}).map(lambda d: d["a"])',
    'st.sampled_from(["x", "y"]).map(lambda c: c * 2)',
    "st.integers(0, 10).map(lambda n: [0] * n)",
    "st.floats(allow_nan=False).map(lambda x: x ** 2)",
]


@pytest.mark.parametrize("expr", LEGIT_EXPRESSIONS)
def test_legit_expressions_validate_eval_and_draw(expr):
    validate_expr(expr)
    assert isinstance(_eval_override(expr), SearchStrategy)
    result = build_plan(make_pair("def f(x):\n    return x"), {"x": expr})
    assert isinstance(result, StrategyPlan), result.detail
    assert draw(result, 20)


@pytest.mark.parametrize("expr", [
    "st.just((lambda x: x * 1000)('a' * 1000))",
    "st.just((lambda x, y: x * y)('a', 10**9))",
    "st.just((lambda f: f(f, 28))(lambda f, n: 1 if n == 0 else f(f, n - 1) + f(f, n - 1)))",
    "(lambda f: f(f))(lambda f: st.deferred(lambda: f(f)))",
    "st.integers(0, 5).map(lambda f: f(f))",
    "st.lists(st.integers()).map(lambda xs: [f(x) for x in xs for f in [len]])",
    "st.just([lambda x: x for _ in range(2)])",
    "st.just((lambda: 1) if True else (lambda: 2))",
])
def test_validate_expr_rejects_self_application_and_stray_lambdas(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.integers(0, 5).map(lambda x: x + 1)",
    "st.builds(lambda a, b: a + b, st.integers(), st.integers())",
    "st.integers(0, 5).flatmap(lambda n: st.just(n))",
    "st.just([1 for x in range(3)])",
])
def test_validate_expr_accepts_lambdas_passed_as_arguments(expr):
    validate_expr(expr)


@pytest.mark.parametrize("expr", [
    "st.just([x for _ in range(10000) for x in range(10000)])",
    "st.just(sorted(x for _ in range(10000) for x in range(10000)))",
    "st.just(''.join('a' * 1000 for _ in range(10000) for _ in range(100)))",
    "st.just([[y for y in range(2)] for _ in range(2)])",
    "st.just([x for x in [1] if [y for y in [2]]])",
])
def test_validate_expr_rejects_multi_clause_and_nested_comprehensions(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.just(bytes(source=10**9))",
    "st.just(bytes('a' * 10000, 'utf-32', 'strict'))",
    "st.just(bytes(('a' * 1000).replace('a', 'a' * 1000), 'utf-8', 'strict'))",
])
def test_bytes_paths_reject_keywords_and_oversized_results(expr):
    try:
        validate_expr(expr)
    except StrategyError:
        return
    with pytest.raises(StrategyError):
        _eval_override(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


def test_bytes_small_three_arg_and_keyword_rejection():
    assert isinstance(_eval_override("st.just(bytes('abc', 'utf-8', 'strict'))"), SearchStrategy)
    assert isinstance(_eval_override("st.just(bytes([1, 2, 3]))"), SearchStrategy)
    with pytest.raises(StrategyError):
        _eval_override("st.just(bytes(source=3))")


@pytest.mark.parametrize("expr", [
    "st.binary(min_size=10**9)",
    "st.text(max_size=1001)",
    "st.lists(st.integers(), max_size=10**9)",
    "st.sets(st.integers(), min_size=1001)",
    "st.frozensets(st.integers(), max_size=1001)",
    "st.dictionaries(st.integers(), st.integers(), max_size=1001)",
    "st.recursive(st.integers(), lambda c: st.lists(c, min_size=2, max_size=2), max_leaves=10**9)",
])
def test_size_arguments_over_cap_fail_at_eval(expr):
    validate_expr(expr)
    with pytest.raises(StrategyError):
        _eval_override(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.binary(min_size=1, max_size=1000)",
    "st.text(min_size=1, max_size=1000)",
    "st.lists(st.integers(), min_size=0, max_size=1000)",
    "st.sets(st.integers(), max_size=1000)",
    "st.frozensets(st.integers(), max_size=1000)",
    "st.dictionaries(st.integers(), st.integers(), max_size=1000)",
    "st.recursive(st.integers(), lambda c: st.lists(c, min_size=1, max_size=1), max_leaves=1000)",
])
def test_size_arguments_at_cap_eval(expr):
    validate_expr(expr)
    assert isinstance(_eval_override(expr), SearchStrategy)


def test_size_wrappers_are_transparent_for_draws():
    result = build_plan(make_pair("def f(x):\n    return x"),
                        {"x": "st.lists(st.integers(), min_size=2, max_size=2)"})
    assert isinstance(result, StrategyPlan), result.detail
    for ca in draw(result, 20):
        assert len(ca.args[0]) == 2


@pytest.mark.parametrize("expr", [
    "st.just((1).to_bytes(10**9, 'big'))",
    "st.integers(0, 255).map(lambda n: n.to_bytes(1, 'big'))",
    "st.just('a'.ljust(10**9))",
    "st.just('a'.rjust(10**9))",
    "st.just('a'.center(10**9))",
    "st.just('1'.zfill(10**9))",
    "st.just('\\t'.expandtabs(10**9))",
])
def test_validate_expr_rejects_unbounded_allocating_methods(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.just(bytes(10**9))",
    "st.just(list(range(10**9)))",
    "st.just([0 for _ in range(10**9)])",
    "st.just(list(range(0, 10**9)))",
    "st.just(b''.join(bytes(1) for _ in range(10**9)))",
])
def test_eval_rejects_oversized_range_and_bytes(expr):
    with pytest.raises(StrategyError):
        _eval_override(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


def test_bounded_range_and_bytes_allow_small_sizes():
    assert isinstance(_eval_override("st.just(bytes(10))"), SearchStrategy)
    assert isinstance(_eval_override("st.just(bytes('abc', 'utf-8'))"), SearchStrategy)
    assert isinstance(_eval_override("st.just(bytes([1, 2, 3]))"), SearchStrategy)
    assert isinstance(_eval_override("st.just(list(range(10)))"), SearchStrategy)
    assert isinstance(_eval_override("st.just(list(range(0, 20, 2)))"), SearchStrategy)


@pytest.mark.parametrize("expr", [
    "st.dates().map(lambda d: d.isoformat())",
    "st.integers(0, 5).flatmap(lambda n: st.lists(st.integers(), min_size=n, max_size=n))",
    'st.builds(lambda a, b: f"{a}.{b}", st.integers(0, 9), st.integers(0, 9))',
    "st.lists(st.integers(), min_size=1).map(lambda xs: xs[0])",
    "st.text().map(lambda s: s.strip().lower())",
    "st.integers(min_value=-10**12, max_value=10**12)",
    "st.integers(min_value=-1000000000000, max_value=1000000000000)",
    "st.text(max_size=5).map(lambda s: s * 3)",
    "st.lists(st.integers(), max_size=3).map(lambda xs: xs + [0])",
    "st.binary(min_size=1, max_size=1)",
])
def test_validate_and_eval_accept_required_phase2_expressions(expr):
    validate_expr(expr)
    assert isinstance(_eval_override(expr), SearchStrategy)


@pytest.mark.parametrize("expr", [
    "_binop",
    "_method",
    "_check_value",
    "st.just(_binop)",
    "(lambda _binop: _binop)(1)",
    "st.just(1 + _binop)",
    "[x for _binop in [1]]",
])
def test_validate_expr_rejects_leading_underscore_names(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)


def test_transformed_eval_matches_original_operators_and_methods():
    assert isinstance(_eval_override("st.just('a' + 'b')"), SearchStrategy)
    assert isinstance(_eval_override("st.just('a'.replace('a', 'b'))"), SearchStrategy)
    plan = build_plan(make_pair("def f(x):\n    return x"), {"x": "st.just((1 + 2) * 3)"})
    assert isinstance(plan, StrategyPlan), plan.detail
    assert draw(plan, 5)[0].args == (9,)


def test_translate_is_not_a_safe_method():
    import seam_diff.strategy as strategy_mod

    assert "translate" not in strategy_mod.SAFE_METHODS
    with pytest.raises(StrategyError):
        validate_expr("st.just(('a' * 1000).translate({97: 'a' * 1000}))")


@pytest.mark.parametrize("expr", [
    'st.just(f\'{"a" * 1000}\' * 1000)',
    "st.just('a'.replace('a', 'a' * 1000).replace('a', 'a' * 1000).replace('a', 'a' * 1000))",
    "st.just(b'a'.replace(b'a', b'a' * 1000).replace(b'a', b'a' * 1000).replace(b'a', b'a' * 1000))",
    "st.just(''.join('a' * 1000 for _ in range(10000)))",
    "st.just(','.join(['a' * 1000] * 20))",
    "st.just('%1000000000d' % 1)",
    "st.just('%*d' % (1000000000, 1))",
    "st.just(b'%1000000000d' % 1)",
    "st.just([[0] * 1000 for _ in range(1000)])",
])
def test_runtime_helpers_reject_amplification(expr):
    validate_expr(expr)
    with pytest.raises(StrategyError):
        _eval_override(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


@pytest.mark.parametrize("expr", [
    "st.just([[0] * 1000 for _ in range(10000)])",
    "st.just([[0] * 1000 for x in range(10000)])",
    "st.just(''.join('a' * 10000 for _ in range(10000)))",
    "st.lists(st.lists(st.integers(), min_size=1000, max_size=1000), min_size=1000, max_size=1000)",
    "st.lists(st.lists(st.text(min_size=1000, max_size=1000), min_size=1000, max_size=1000), min_size=1000, max_size=1000)",
    "st.lists(st.text(min_size=100, max_size=100), min_size=100, max_size=100)",
    "st.lists(st.lists(st.integers(), min_size=100, max_size=100), min_size=100, max_size=100)",
    "st.lists(st.lists(st.text(min_size=100, max_size=100), min_size=100, max_size=100), min_size=100, max_size=100)",
    "st.text(max_size=1000).map(lambda s: s + s).map(lambda s: s + s).map(lambda s: s + s).map(lambda s: s + s).map(lambda s: s + s)",
    'st.text(max_size=1000).map(lambda s: s.encode("utf-32").hex()).map(lambda s: s.encode("utf-32").hex())',
])
def test_eval_rejects_amplification_before_draw(expr):
    validate_expr(expr)
    with pytest.raises(StrategyError):
        _eval_override(expr)
    result = build_plan(make_pair("def f(x: int):\n    ..."), {"x": expr})
    assert isinstance(result, NoStrategy)


def test_comprehensions_and_join_remain_bounded_but_functional():
    plan = build_plan(make_pair("def f(x):\n    return x"), {
        "x": "st.just([a + b for (a, [b, c]) in [[1, [2, 3]]]])",
    })
    assert isinstance(plan, StrategyPlan), plan.detail
    assert draw(plan, 1)[0].args == ([3],)
    gen_plan = build_plan(make_pair("def f(x):\n    return x"), {
        "x": "st.just(list(x * x for x in range(5)))",
    })
    assert isinstance(gen_plan, StrategyPlan), gen_plan.detail
    assert draw(gen_plan, 1)[0].args == ([0, 1, 4, 9, 16],)

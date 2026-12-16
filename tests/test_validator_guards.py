"""Validator guards: helper shadowing, permutation caps, and keyword-argument bounding."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, seed as hyp_seed
from hypothesis import settings as hyp_settings

from seam_diff.strategy import StrategyError, _eval_override, validate_expr

ROOT = Path(__file__).resolve().parent.parent
DRAW_TIMEOUT_S = 20.0

_CHILD_CODE = r"""
import json, sys

expr = sys.stdin.read()
import seam_diff.strategy as strat
from hypothesis import HealthCheck, Phase, given, seed as hyp_seed, settings

status = None
detail = ""
strategy = None
try:
    try:
        strat.validate_expr(expr)
    except strat.StrategyError as exc:
        status, detail = "validate", str(exc)[:200]
    if status is None:
        try:
            strategy = strat._eval_override(expr)
        except strat.StrategyError as exc:
            status, detail = "eval", str(exc)[:200]
    if status is None:
        @hyp_seed(0)
        @given(v=strategy)
        @settings(max_examples=5, database=None, deadline=None,
                  phases=[Phase.generate], suppress_health_check=list(HealthCheck))
        def prop(v):
            pass
        try:
            prop()
        except strat.StrategyError as exc:
            status, detail = "draw", str(exc)[:200]
        if status is None:
            status = "ok"
except BaseException as exc:
    status, detail = status or "crash", type(exc).__name__ + ": " + str(exc)[:200]
print(json.dumps({"status": status, "detail": detail}))
"""


def run_draw_child(expr: str) -> dict:
    """Draw in a subprocess so a regression that hangs fails instead of stalling pytest."""
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + existing if existing else "")
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD_CODE],
        input=expr.encode("utf-8"), capture_output=True,
        timeout=DRAW_TIMEOUT_S, cwd=str(ROOT), env=env,
    )
    lines = proc.stdout.decode("utf-8", "replace").strip().splitlines()
    return json.loads(lines[-1]) if lines else {"status": "crash", "detail": "no output"}


def draw_in_process(strategy, prop=None):
    @hyp_seed(0)
    @given(v=strategy)
    @hyp_settings(max_examples=5, database=None, deadline=None,
                  suppress_health_check=list(HealthCheck))
    def collect(v):
        if prop is not None:
            prop(v)

    collect()


# --- fix 1: helper shadowing --------------------------------------------------


@pytest.mark.parametrize("expr", [
    "st.just(1).map(lambda _SKIP: [x for x in range(10) if x > 5])",
    "st.just([1 + 2 for _binop in [1]])",
    "st.integers().map(lambda _method: 1)",
    "st.integers().map(lambda *_comp: 1)",
    "st.integers().map(lambda **_builtin: 1)",
    "st.integers().map(lambda *, _check_value: 1)",
    "st.sampled_from([x for _tag_lambda in [1]])",
])
def test_validator_rejects_helper_shadowing_names(expr):
    with pytest.raises(StrategyError):
        validate_expr(expr)


def test_underscore_wildcard_comprehension_still_passes():
    expr = "st.lists(st.integers()).map(lambda xs: [_ for _ in xs])"
    validate_expr(expr)
    draw_in_process(_eval_override(expr), prop=lambda v: isinstance(v, list))


# --- fix 2: permutation size cap ----------------------------------------------


def test_permutations_input_size_capped_at_eval():
    with pytest.raises(StrategyError):
        _eval_override("st.permutations(range(10000))")


def test_small_permutations_draws_and_is_bounded_by_length():
    strategy = _eval_override("st.permutations([1, 2, 3])")
    assert strategy.min_weight == strategy.max_weight == 6
    result = run_draw_child("st.permutations([1, 2, 3])")
    assert result["status"] == "ok", result


# --- fix 3: keyword argument bounding -----------------------------------------


@pytest.mark.parametrize("expr", [
    "st.lists(elements=st.lists(elements=st.text(min_size=1000, max_size=1000), min_size=1000), min_size=1000)",
    "st.dictionaries(keys=st.text(min_size=1000, max_size=1000), values=st.text(min_size=1000, max_size=1000), min_size=1000)",
])
def test_keyword_builder_forms_are_bounded_at_eval(expr):
    with pytest.raises(StrategyError):
        _eval_override(expr)


@pytest.mark.parametrize("expr", [
    "st.lists(st.lists(st.text(min_size=1000, max_size=1000), min_size=1000), min_size=1000)",
    "st.dictionaries(st.text(min_size=1000, max_size=1000), st.text(min_size=1000, max_size=1000), min_size=1000)",
])
def test_positional_builder_forms_are_bounded_identically(expr):
    with pytest.raises(StrategyError):
        _eval_override(expr)


@pytest.mark.parametrize("expr", [
    "st.integers(1000, 1000).flatmap(lambda n: st.lists(elements=st.text(min_size=n, max_size=n), min_size=n))",
    "st.integers(1000, 1000).flatmap(lambda n: st.lists(st.text(min_size=n, max_size=n), min_size=n))",
])
def test_flatmap_keyword_and_positional_elements_are_bounded_at_draw(expr):
    result = run_draw_child(expr)
    assert result["status"] == "draw", result

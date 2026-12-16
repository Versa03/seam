"""Numeric resource bounds for strategy expressions. See docs/CONTRACTS.md section 5."""
from __future__ import annotations

import os
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings

import seam_diff.strategy as strat


ROOT = Path(__file__).resolve().parent.parent

_CHILD = r"""
import sys
from hypothesis import HealthCheck, given, settings
import seam_diff.strategy as strat

expr = sys.stdin.read()
try:
    strategy = strat._eval_override(expr)
except strat.StrategyError as exc:
    print("rejected_eval:" + str(exc))
    raise SystemExit(0)
try:
    @given(value=strategy)
    @settings(max_examples=20, database=None, deadline=None,
              suppress_health_check=list(HealthCheck))
    def prop(value):
        pass
    prop()
except strat.StrategyError as exc:
    print("rejected_draw:" + str(exc))
else:
    print("ok")
"""


def run_expr(expr: str, timeout: int = 20) -> str:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.pop("FIREWORKS_API_KEY", None)
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD],
        input=expr.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(ROOT),
        env=env,
        timeout=timeout,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    return proc.stdout.decode("utf-8", "replace").strip()


REPROS = [
    "st.fractions(min_value=2, max_value=3).map(lambda f: f ** 1000000)",
    "st.fractions(min_value=2, max_value=3)"
    + ".map(lambda f: f * f)" * 18,
    "st.decimals(min_value=2, max_value=3, places=2).map(lambda d: d ** 1000000)",
]


@pytest.mark.parametrize("expr", REPROS)
def test_numeric_repros_raise_strategy_error_at_draw(expr):
    outcome = run_expr(expr)
    assert outcome.startswith("rejected_draw:"), outcome


LEGIT = [
    ("st.fractions(1, 3).map(lambda f: f * 2)", Fraction),
    ("st.decimals(0, 10, places=2).map(lambda d: d + 1)", object),
    ("st.complex_numbers(max_magnitude=10).map(lambda c: c * c)", complex),
]


@pytest.mark.parametrize("expr,expected_type", LEGIT)
def test_legit_numeric_maps_draw_twenty_examples(expr, expected_type):
    strategy = strat._eval_override(expr)
    seen = []

    @given(value=strategy)
    @settings(max_examples=20, database=None, deadline=None,
              suppress_health_check=list(HealthCheck))
    def prop(value):
        seen.append(value)

    prop()
    assert len(seen) == 20
    if expected_type is not object:
        assert all(isinstance(value, expected_type) for value in seen)

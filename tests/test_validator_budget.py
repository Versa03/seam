"""Regression tests for deterministic draw work budgets."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

_REPRO_CODE = r"""
import json, sys, time
import seam_diff.strategy as strat
from hypothesis import HealthCheck, Phase, given, seed as hyp_seed, settings

expr = sys.argv[1]
strategy = strat._eval_override(expr)
started = time.monotonic()
result = "ok"
outcome = "ok"
try:
    @hyp_seed(0)
    @given(value=strategy)
    @settings(max_examples=20, database=None, deadline=None, phases=[Phase.generate], suppress_health_check=list(HealthCheck))
    def prop(value):
        pass
    prop()
except BaseException as exc:
    result = type(exc).__name__
    outcome = f"{result}: {exc}"
print(json.dumps({"result": result, "outcome": outcome, "elapsed": time.monotonic() - started}))
"""

REPROS = [
    "st.integers().filter(lambda x: len([0 for _ in range(10000)]) < 0)",
    "st.integers().filter(lambda x: sorted(range(10000), reverse=True) == [])",
    "st.text(min_size=1000, max_size=1000).filter(lambda s: s.replace('a', 'b') == 'impossible')",
    "st.builds(lambda a, b, c, d, e, f, g, h, i, j, k, l, m, n, o, p, q, r, s, t: a, "
    + ", ".join(["st.text(min_size=1000, max_size=1000)"] * 20)
    + ")",
]


def _env() -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + existing if existing else "")
    return env


@pytest.mark.parametrize("expr", REPROS)
def test_repro_bounded_in_subprocess(expr: str) -> None:
    proc = subprocess.run(
        [sys.executable, "-c", _REPRO_CODE, expr],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
        env=_env(),
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert not payload["result"].startswith("Flaky"), payload
    assert "Flaky" not in payload["outcome"], payload
    assert payload["result"] in ("StrategyError", "Unsatisfiable"), payload
    assert payload["elapsed"] < 10.0, payload


def test_pathological_strategy_same_seed_same_outcome_in_fresh_subprocesses() -> None:
    expr = REPROS[0]

    def run_once() -> dict:
        proc = subprocess.run(
            [sys.executable, "-c", _REPRO_CODE, expr],
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(ROOT),
            env=_env(),
        )
        assert proc.returncode == 0, proc.stderr
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        assert not payload["result"].startswith("Flaky"), payload
        return payload

    first = run_once()
    second = run_once()
    assert first["outcome"] == second["outcome"], (first, second)


def _draw_values(expr: str, seed: int = 0, examples: int = 20) -> list[tuple[str, int]]:
    import seam_diff.strategy as strat
    from hypothesis import HealthCheck, Phase, given, seed as hyp_seed, settings

    strategy = strat._eval_override(expr)
    out: list[tuple[str, int]] = []

    @hyp_seed(seed)
    @given(value=strategy)
    @settings(
        max_examples=examples,
        database=None,
        deadline=None,
        phases=[Phase.generate],
        suppress_health_check=list(HealthCheck),
    )
    def prop(value: object) -> None:
        out.append((repr(value), strat._Guarded._last_steps))

    prop()
    return out


def test_legit_expressions_draw_within_budget() -> None:
    from tools.validator_fuzz import LEGIT

    import seam_diff.strategy as strat

    for expr in LEGIT:
        drawn = _draw_values(expr)
        assert drawn, expr
        assert all(0 < steps <= strat._Guarded._STEP_BUDGET for _, steps in drawn), expr


def test_recursive_large_list_draws_within_budget() -> None:
    import seam_diff.strategy as strat

    expr = (
        "st.recursive(st.integers(), lambda c: st.lists(c, min_size=1000, max_size=1000), "
        "max_leaves=1000)"
    )
    drawn = _draw_values(expr, seed=0, examples=5)
    assert drawn
    assert all(0 < steps <= strat._Guarded._STEP_BUDGET for _, steps in drawn), drawn


def test_same_seed_draws_identical_values_and_steps() -> None:
    expr = "st.lists(st.text(max_size=5), max_size=5).map(lambda xs: ','.join(xs))"
    first = _draw_values(expr, seed=7)
    second = _draw_values(expr, seed=7)
    assert first == second
    assert any(steps > 0 for _, steps in first)


def test_exception_restores_draw_state() -> None:
    import seam_diff.strategy as strat

    strategy = strat._eval_override(
        "st.integers().filter(lambda x: len([0 for _ in range(10000)]) < 0)"
    )

    class FailingData:
        def draw(self, inner: object) -> object:
            raise strat.StrategyError("boom")

    with pytest.raises(strat.StrategyError):
        strat._Guarded(strategy).do_draw(FailingData())
    assert strat._DRAW_DEPTH == 0
    assert strat._FILTER_DEPTH == 0
    assert strat._Guarded._started == 0.0
    assert strat._Guarded._steps <= strat._Guarded._STEP_BUDGET


def test_success_restores_draw_state() -> None:
    import seam_diff.strategy as strat

    drawn = _draw_values("st.integers().filter(lambda x: x >= 0)", seed=3)
    assert len(drawn) == 20
    assert strat._DRAW_DEPTH == 0
    assert strat._FILTER_DEPTH == 0
    assert strat._Guarded._started == 0.0

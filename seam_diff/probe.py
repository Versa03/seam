"""Probe run for the strategy repair loop (docs/CONTRACTS.md section 11.3). Builder C owns this file."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from hypothesis import HealthCheck, Phase, Verbosity, given
from hypothesis import seed as hyp_seed
from hypothesis import settings

from seam_diff import codec
from seam_diff.model import Config, FunctionPair, UnreachedBranch, module_name
from seam_diff.strategy import StrategyPlan


@dataclass(frozen=True)
class ProbeResult:
    inputs_run: int  # examples that were not inconclusive (timeouts and crashes do not count)
    rejected: int  # examples where the old side raised
    branch_pct: float | None  # old-side branch coverage of the function span; None when it has no branches
    unreached: tuple[UnreachedBranch, ...] = ()
    rejected_samples: tuple[str, ...] = ()  # up to 3 entries, "f(<canon args>) -> builtins.ValueError: msg"
    error: str | None = None  # the strategy could not be drawn from (Unsatisfiable, InvalidArgument, eval error)

    @property
    def rejection_rate(self) -> float:
        return 1.0 if self.inputs_run == 0 else self.rejected / self.inputs_run


class _Stop(BaseException):
    pass


def _settings_kwargs(max_examples: int) -> dict[str, Any]:
    return dict(
        parent=None,
        max_examples=max_examples,
        derandomize=False,
        database=None,
        deadline=None,
        print_blob=False,
        report_multiple_bugs=False,
        stateful_step_count=50,
        suppress_health_check=list(HealthCheck),
        verbosity=Verbosity.quiet,
        phases=[Phase.explicit, Phase.generate],
    )


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _render_call(args: tuple, kwargs: dict) -> str:
    parts = [codec.canon_repr(a) for a in args]
    parts.extend(f"{k}={codec.canon_repr(v)}" for k, v in kwargs.items())
    return f"f({', '.join(parts)})"


def _stop_cov(old: Any, old_module: str, pair: FunctionPair) -> None:
    if pair.old_span is None:
        return
    try:
        old.cov_stop(old_module, pair.old_span)
    except Exception:
        pass


def probe(pair: FunctionPair, plan: StrategyPlan, old: Any, cfg: Config, seed: int,
          n: int | None = None) -> ProbeResult:
    old_module = module_name(pair.old_path or pair.path)
    qualname = pair.qualname
    try:
        strategy = plan.hypothesis()
    except Exception as exc:
        return ProbeResult(0, 0, None, error=_error_text(exc))
    try:
        loaded = old.load(old_module, qualname)
    except Exception as exc:
        return ProbeResult(0, 0, None, error=_error_text(exc))
    if not loaded.ok:
        detail = f"load failed: {loaded.error}"
        if loaded.detail:
            detail = f"{detail}: {loaded.detail}"
        return ProbeResult(0, 0, None, error=detail)
    if pair.old_span is not None:
        try:
            old.cov_start(old_module)
        except Exception as exc:
            return ProbeResult(0, 0, None, error=_error_text(exc))

    state: dict[str, Any] = {"run": 0, "rejected": 0, "samples": [], "io": None}
    count = n or cfg.probe_examples

    @hyp_seed(seed)
    @given(ca=strategy)
    @settings(**_settings_kwargs(count))
    def prop(ca: Any) -> None:
        obs = old.call(old_module, qualname, ca.args, ca.kwargs, seed, cfg.timeout_s)
        if obs.kind == "io":
            state["io"] = obs.io_event or "io"
            raise _Stop()
        if obs.kind in ("timeout", "crash"):
            return
        state["run"] += 1
        if obs.kind == "raise":
            state["rejected"] += 1
            if len(state["samples"]) < 3:
                call = _render_call(ca.args, ca.kwargs)
                state["samples"].append(f"{call} -> {obs.exc_type}: {obs.exc_msg}")

    try:
        prop()
    except _Stop:
        pass
    except Exception as exc:
        _stop_cov(old, old_module, pair)
        return ProbeResult(0, 0, None, error=_error_text(exc))

    error: str | None = None
    if state["io"] is not None:
        error = f"io_observed: {state['io']}"
    branch_pct: float | None = None
    unreached: tuple[UnreachedBranch, ...] = ()
    if pair.old_span is not None:
        try:
            stats = old.cov_stop(old_module, pair.old_span)
            branch_pct = stats.branch_pct
            unreached = tuple(stats.unreached)
        except Exception as exc:
            if error is None:
                error = _error_text(exc)
    return ProbeResult(
        inputs_run=state["run"],
        rejected=state["rejected"],
        branch_pct=branch_pct,
        unreached=unreached,
        rejected_samples=tuple(state["samples"]),
        error=error,
    )

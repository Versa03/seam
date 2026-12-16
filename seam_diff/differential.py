"""Hypothesis-driven differential run of one function pair. See docs/CONTRACTS.md section 6."""
from __future__ import annotations

import dataclasses
import hashlib
import time
from typing import TYPE_CHECKING, Any

from hypothesis import HealthCheck, Phase, Verbosity, given
from hypothesis import seed as hyp_seed
from hypothesis import settings
from hypothesis.errors import Flaky, InvalidArgument, Unsatisfiable

from seam_diff import codec
from seam_diff.compare import compare
from seam_diff.model import (
    Config,
    Coverage,
    Divergence,
    DivergenceField,
    FunctionPair,
    FunctionResult,
    Observation,
    PurityReport,
    Reason,
    ResourceProfile,
    Verdict,
    module_name,
)
from seam_diff.profile import TopKSampler, profile_function
from seam_diff.strategy import StrategyPlan

if TYPE_CHECKING:
    from seam_diff.pool import WorkerLike


class _DivergenceFound(Exception):
    def __init__(self, divergence: Divergence) -> None:
        super().__init__(divergence.field)
        self.divergence = divergence


class _IoObserved(BaseException):
    def __init__(self, event: str) -> None:
        super().__init__(event)
        self.event = event


class _RunState:
    def __init__(self) -> None:
        self.io_event: str | None = None
        self.inputs_run = 0
        self.inputs_rejected = 0
        self.inconclusive = 0
        self.first_failure_t: float | None = None
        self.known: dict[Any, Divergence] = {}
        self.known_inputs: dict[Any, tuple[tuple, dict]] = {}
        self.cap_hit = False
        self.unsat_detail: str | None = None
        self.sampler: TopKSampler | None = None


def _input_key(args: tuple, kwargs: dict) -> tuple:
    return (
        tuple(codec.canon_repr(a) for a in args),
        tuple(sorted((k, codec.canon_repr(v)) for k, v in kwargs.items())),
    )


def _call_seed(seed: int, key: tuple) -> int:
    payload = repr((seed, key)).encode("utf-8", "surrogatepass")
    return int.from_bytes(hashlib.sha256(payload).digest()[:8], "big")


def call_seed(seed: int, args: tuple, kwargs: dict) -> int:
    return _call_seed(seed, _input_key(args, kwargs))


def _raise_divergence(divergence: Divergence) -> None:
    raise _DivergenceFound(divergence)


def _make_divergence(field: DivergenceField, old: Observation, new: Observation,
                     args: tuple, kwargs: dict) -> Divergence:
    args_repr = tuple(codec.canon_repr(a) for a in args)
    kwargs_repr = {k: codec.canon_repr(v) for k, v in kwargs.items()}
    try:
        args_encoded: Any = codec.encode((args, kwargs))
    except codec.CodecError:
        args_encoded = None
    return Divergence(args_repr=args_repr, kwargs_repr=kwargs_repr, args_encoded=args_encoded,
                      field=field, old=old, new=new, shrunk=True)


def _settings_kwargs(max_examples: int, phases: list) -> dict:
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
        phases=phases,
    )


def _unsat_detail(exc: BaseException) -> str:
    return f"Hypothesis could not generate inputs: {type(exc).__name__}: {exc}"


def _draw_error(exc: BaseException) -> str:
    return f"strategy draw failed: {type(exc).__name__}: {exc}"


def _self_check(plan: StrategyPlan, module: str, qualname: str, old: Any, old2: Any,
                cfg: Config, seed: int) -> tuple[Reason, str] | None:
    try:
        strategy = plan.hypothesis()
    except (Unsatisfiable, InvalidArgument) as exc:
        return Reason.NO_STRATEGY, _unsat_detail(exc)
    except Exception as exc:
        return Reason.NO_STRATEGY, _draw_error(exc)
    io_event: str | None = None
    nondet_field: DivergenceField | None = None

    @hyp_seed(seed + 1)
    @given(ca=strategy)
    @settings(**_settings_kwargs(cfg.self_check_inputs, [Phase.explicit, Phase.generate]))
    def prop(ca: Any) -> None:
        nonlocal io_event, nondet_field
        if io_event is not None or nondet_field is not None:
            return
        call_seed_value = call_seed(seed + 1, ca.args, ca.kwargs)
        first = old.call(module, qualname, ca.args, ca.kwargs, call_seed_value, cfg.timeout_s)
        second = old.call(module, qualname, ca.args, ca.kwargs, call_seed_value, cfg.timeout_s)
        third = old2.call(module, qualname, ca.args, ca.kwargs, call_seed_value, cfg.timeout_s)
        for obs in (first, second, third):
            if obs.kind == "io":
                io_event = obs.io_event or "io"
                return
        if first.kind == "timeout" and second.kind == "timeout" and third.kind == "timeout":
            return
        for a, b in ((first, second), (first, third), (second, third)):
            field = compare(a, b, float_tol=cfg.float_tol, compare_messages=cfg.compare_messages)
            if field is not None:
                nondet_field = field
                return

    try:
        prop()
    except (Unsatisfiable, InvalidArgument) as exc:
        return Reason.NO_STRATEGY, _unsat_detail(exc)
    except Flaky:
        return Reason.NO_STRATEGY, "strategy draws were not repeatable (Hypothesis Flaky)"
    except Exception as exc:
        return Reason.NO_STRATEGY, _draw_error(exc)
    if io_event is not None:
        return Reason.IO_OBSERVED, f"audit event {io_event!r} during the self-check"
    if nondet_field is not None:
        return Reason.NONDETERMINISTIC, f"repeated calls diverged on field {nondet_field!r}"
    return None


def _stop_coverage(pair: FunctionPair, old_module: str, new_module: str, old: Any, new: Any) -> Coverage | None:
    if pair.old_span is None or pair.new_span is None:
        return None
    old_stats = old.cov_stop(old_module, pair.old_span)
    new_stats = new.cov_stop(new_module, pair.new_span)
    return Coverage(old_branch_pct=old_stats.branch_pct, new_branch_pct=new_stats.branch_pct,
                    old_unreached=tuple(old_stats.unreached))


def run_function(pair: FunctionPair, plan: StrategyPlan, old: Any, new: Any, old2: Any,
                 cfg: Config, seed: int, purity: PurityReport) -> FunctionResult:
    started = time.monotonic()
    old_module = module_name(pair.old_path or pair.path)
    new_module = module_name(pair.path)
    qualname = pair.qualname

    def finish(verdict: Verdict, reason: Reason | None = None, detail: str | None = None,
               coverage: Coverage | None = None, divergence: Divergence | None = None,
               state: _RunState | None = None, repro: str | None = None,
               resources: ResourceProfile | None = None) -> FunctionResult:
        st = state or _RunState()
        return FunctionResult(
            pair=pair, verdict=verdict, reason=reason, detail=detail,
            inputs_run=st.inputs_run, inputs_rejected=st.inputs_rejected,
            inconclusive=st.inconclusive, coverage=coverage, strategy=plan.info,
            divergence=divergence, purity=purity, resources=resources, repro=repro,
            elapsed_s=time.monotonic() - started,
        )

    # 1. load
    for side, worker, mod in (("old", old, old_module), ("new", new, new_module), ("old2", old2, old_module)):
        result = worker.load(mod, qualname)
        if not result.ok:
            parts = [f"{side} worker: {result.error}"]
            if result.detail:
                parts.append(f": {result.detail}")
            return finish(Verdict.UNVERIFIABLE, Reason.IMPORT_FAILED, "".join(parts))

    # 2. self-check
    self_check = _self_check(plan, old_module, qualname, old, old2, cfg, seed)
    if self_check is not None:
        reason, detail = self_check
        return finish(Verdict.UNVERIFIABLE, reason, detail)

    # 3. differential
    state = _RunState()
    if cfg.profile_resources:
        state.sampler = TopKSampler(k=5)
    old.cov_start(old_module)
    new.cov_start(new_module)
    diff_start = time.perf_counter()
    try:
        strategy = plan.hypothesis()
    except (Unsatisfiable, InvalidArgument) as exc:
        coverage = _stop_coverage(pair, old_module, new_module, old, new)
        return finish(Verdict.UNVERIFIABLE, Reason.NO_STRATEGY, _unsat_detail(exc),
                      coverage=coverage, state=state)
    except Exception as exc:
        coverage = _stop_coverage(pair, old_module, new_module, old, new)
        return finish(Verdict.UNVERIFIABLE, Reason.NO_STRATEGY, _draw_error(exc),
                      coverage=coverage, state=state)

    @hyp_seed(seed)
    @given(ca=strategy)
    @settings(**_settings_kwargs(cfg.max_examples, [Phase.explicit, Phase.generate, Phase.shrink]))
    def prop(ca: Any) -> None:
        if state.io_event is not None:
            raise _IoObserved(state.io_event)
        key = _input_key(ca.args, ca.kwargs)
        in_generate = state.first_failure_t is None
        if in_generate:
            if time.perf_counter() - diff_start >= cfg.time_budget_s:
                return
        elif time.perf_counter() - state.first_failure_t >= cfg.shrink_cap_s:
            # Past the cap, replay recorded failures without calling the workers. Before it, every
            # replay calls both sides again so Hypothesis can catch a failure that does not repeat.
            known = state.known.get(key)
            if known is not None:
                _raise_divergence(known)
            state.cap_hit = True
            return
        call_seed_value = _call_seed(seed, key)
        old_obs = old.call(old_module, qualname, ca.args, ca.kwargs, call_seed_value, cfg.timeout_s)
        new_obs = new.call(new_module, qualname, ca.args, ca.kwargs, call_seed_value, cfg.timeout_s)
        if old_obs.kind == "io":
            state.io_event = old_obs.io_event or "io"
            raise _IoObserved(state.io_event)
        if new_obs.kind == "io":
            state.io_event = new_obs.io_event or "io"
            raise _IoObserved(state.io_event)
        if old_obs.kind == new_obs.kind and old_obs.kind in ("timeout", "crash"):
            if in_generate:
                state.inconclusive += 1
            return
        field = compare(old_obs, new_obs, float_tol=cfg.float_tol,
                        compare_messages=cfg.compare_messages)
        if field is None:
            if in_generate:
                state.inputs_run += 1
                if old_obs.kind == "raise" and new_obs.kind == "raise":
                    state.inputs_rejected += 1
                if (state.sampler is not None
                        and old_obs.kind == "return" and new_obs.kind == "return"):
                    try:
                        state.sampler.add(ca.args, ca.kwargs)
                    except Exception:
                        pass
            return
        if in_generate:
            state.inputs_run += 1
        divergence = _make_divergence(field, old_obs, new_obs, ca.args, ca.kwargs)
        state.known[key] = divergence
        state.known_inputs[key] = (ca.args, ca.kwargs)
        if in_generate:
            state.first_failure_t = time.perf_counter()
        _raise_divergence(divergence)

    divergence: Divergence | None = None
    draw_error: str | None = None
    try:
        prop()
    except _DivergenceFound as exc:
        divergence = exc.divergence
    except _IoObserved:
        pass
    except (Unsatisfiable, InvalidArgument) as exc:
        state.unsat_detail = _unsat_detail(exc)
    except Flaky:
        coverage = _stop_coverage(pair, old_module, new_module, old, new)
        if state.io_event is not None:
            return finish(Verdict.UNVERIFIABLE, Reason.IO_OBSERVED,
                          f"audit event {state.io_event!r} during the differential run",
                          coverage=coverage, state=state)
        if state.known:
            first_key = next(iter(state.known))
            recorded = state.known[first_key]
            raw_inputs = state.known_inputs.get(first_key)
            if raw_inputs is not None:
                args, kwargs = raw_inputs
                re_seed = _call_seed(seed, first_key)
                reproduced = True
                re_called_old: Observation | None = None
                re_called_new: Observation | None = None
                for worker, module, expected, side in (
                    (old, old_module, recorded.old, "old"),
                    (old, old_module, recorded.old, "old"),
                    (new, new_module, recorded.new, "new"),
                    (new, new_module, recorded.new, "new"),
                ):
                    obs = worker.call(module, qualname, args, kwargs, re_seed, cfg.timeout_s)
                    if obs.kind == "io":
                        state.io_event = obs.io_event or "io"
                        return finish(Verdict.UNVERIFIABLE, Reason.IO_OBSERVED,
                                      f"audit event {state.io_event!r} during the differential run",
                                      coverage=coverage, state=state)
                    if compare(obs, expected, float_tol=None,
                               compare_messages=cfg.compare_messages) is not None:
                        reproduced = False
                        break
                    if side == "old":
                        re_called_old = obs
                    else:
                        re_called_new = obs
                if reproduced and re_called_old is not None and re_called_new is not None:
                    if compare(re_called_old, re_called_new, float_tol=cfg.float_tol,
                               compare_messages=cfg.compare_messages) is None:
                        reproduced = False
                if reproduced:
                    repro = f"seam repro --receipt receipt.json --fn {pair.id}"
                    return finish(Verdict.DIVERGENCE, coverage=coverage,
                                  divergence=dataclasses.replace(recorded, shrunk=False),
                                  state=state, repro=repro)
            return finish(Verdict.UNVERIFIABLE, Reason.NONDETERMINISTIC,
                          "the differential property failed inconsistently on a repeated input",
                          coverage=coverage, state=state)
        return finish(Verdict.UNVERIFIABLE, Reason.NO_STRATEGY,
                      "strategy draws were not repeatable (Hypothesis Flaky)",
                      coverage=coverage, state=state)
    except Exception as exc:
        draw_error = _draw_error(exc)

    # 4.-6. coverage
    coverage = _stop_coverage(pair, old_module, new_module, old, new)

    if draw_error is not None:
        return finish(Verdict.UNVERIFIABLE, Reason.NO_STRATEGY, draw_error,
                      coverage=coverage, state=state)

    # 7. verdict
    if state.io_event is not None:
        return finish(Verdict.UNVERIFIABLE, Reason.IO_OBSERVED,
                      f"audit event {state.io_event!r} during the differential run",
                      coverage=coverage, state=state)
    if divergence is not None:
        if state.cap_hit:
            divergence = dataclasses.replace(divergence, shrunk=False)
        repro = f"seam repro --receipt receipt.json --fn {pair.id}"
        return finish(Verdict.DIVERGENCE, coverage=coverage, divergence=divergence,
                      state=state, repro=repro)
    valid = state.inputs_run - state.inputs_rejected
    if valid < cfg.min_inputs:
        if state.inputs_run == 0 and state.unsat_detail is not None:
            return finish(Verdict.UNVERIFIABLE, Reason.NO_STRATEGY, state.unsat_detail,
                          coverage=coverage, state=state)
        detail = f"{valid} usable inputs ran, fewer than {cfg.min_inputs}"
        if state.unsat_detail is not None:
            detail = f"{detail}; {state.unsat_detail}"
        return finish(Verdict.UNVERIFIABLE, Reason.INSUFFICIENT_INPUTS, detail,
                      coverage=coverage, state=state)
    resources: ResourceProfile | None = None
    if cfg.profile_resources and state.sampler is not None:
        try:
            resources = profile_function(pair, old, new, state.sampler.samples(), cfg, seed)
        except Exception:
            resources = None
    return finish(Verdict.NO_DIVERGENCE_FOUND, coverage=coverage, state=state,
                  resources=resources)

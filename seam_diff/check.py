"""The `seam check` pipeline: pair, gate, run, and assemble a Receipt. CONTRACTS section 1."""
from __future__ import annotations

import ast
import fnmatch
import re
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from seam_diff.model import (
    Config,
    FunctionPair,
    FunctionResult,
    PurityReport,
    Reason,
    Receipt,
    Verdict,
)
from seam_diff.worktree import git, resolve, worktrees

if TYPE_CHECKING:
    from seam_diff.llm import ChatClient

Progress = Callable[[str], None]

_NO_VERDICT_STATUSES = ("skipped", "new", "deleted")

_SYNTH_DETAIL = re.compile(
    r"^(?:parameter '.+' has no annotation and no override|annotation of parameter '.+' is not supported)$"
)


def _unverifiable(pair: FunctionPair, reason: Reason, detail: str | None = None, **extra) -> FunctionResult:
    return FunctionResult(pair=pair, verdict=Verdict.UNVERIFIABLE, reason=reason, detail=detail, **extra)


def repo_name(repo: Path) -> str:
    try:
        url = git(repo, "remote", "get-url", "origin").strip()
    except Exception:
        return repo.resolve().name
    match = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?$", url)
    return match.group(1) if match else repo.resolve().name


def _module_src(repo: Path, sha: str, path: str | None) -> str | None:
    if path is None:
        return None
    try:
        return git(repo, "show", f"{sha}:{path}")
    except Exception:
        return None


def _selected(pair: FunctionPair, cfg: Config, fn_pattern: str | None) -> bool:
    if any(fnmatch.fnmatchcase(pair.id, pat) for pat in cfg.exclude):
        return False
    if fn_pattern and not (fnmatch.fnmatchcase(pair.id, fn_pattern) or fn_pattern in pair.id):
        return False
    return True


def _precheck(pair: FunctionPair, cfg: Config, repo: Path, base_sha: str, head_sha: str):
    """Static gates that need no worker. Returns a FunctionResult to stop, or (purity, plan) to run."""
    from seam_diff.purity import first_reason, static_scan
    from seam_diff.strategy import NO_CONSTANTS, NoStrategy, _entry_for, build_plan

    if pair.callable_kind == "method":
        return _unverifiable(pair, Reason.NEEDS_RECEIVER)
    if pair.callable_kind == "async":
        return _unverifiable(pair, Reason.NO_STRATEGY, "async functions are not supported")
    if pair.signature_compat == "breaking":
        return _unverifiable(pair, Reason.SIGNATURE_CHANGED)
    override = pair.id in cfg.pure
    purity = static_scan(
        pair,
        override=override,
        old_module_src=_module_src(repo, base_sha, pair.old_path or pair.path),
        new_module_src=_module_src(repo, head_sha, pair.path),
    )
    if not purity.pure:
        reason = first_reason(purity)
        flag = next(f for f in purity.static_flags if f.code == reason)
        return _unverifiable(pair, reason, f"{flag.side} line {flag.line}: {flag.detail}", purity=purity)
    overrides = cfg.strategies.get(pair.id, {})
    for pname in overrides:
        entry = _entry_for(ast.arg(arg=pname), overrides, [], NO_CONSTANTS, keyword_only=False)
        if isinstance(entry, NoStrategy):
            return _unverifiable(pair, Reason.NO_STRATEGY, entry.detail, purity=purity)
    plan = build_plan(pair, overrides)
    if isinstance(plan, NoStrategy):
        if cfg.synthesis and _SYNTH_DETAIL.match(plan.detail):
            return purity, plan
        return _unverifiable(pair, Reason.NO_STRATEGY, plan.detail, purity=purity)
    return purity, plan


def run_check(
    repo: Path,
    base: str,
    head: str,
    *,
    seed: int,
    cfg: Config,
    fn_pattern: str | None = None,
    progress: Progress | None = None,
    client: "ChatClient | None" = None,
) -> Receipt:
    from seam_diff.config import fast_model
    from seam_diff.differential import run_function
    from seam_diff.llm import client_from_env
    from seam_diff.pairer import pair_functions
    from seam_diff.pool import WorkerPool
    from seam_diff.probe import probe
    from seam_diff.strategy import NoStrategy, StrategyPlan
    from seam_diff.synth import cache_key, gather_context, seed_for, synthesize

    say = progress or (lambda _msg: None)
    chat = client if client is not None else client_from_env(fast_model(cfg))
    t0 = time.monotonic()
    started_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    base_sha, head_sha = resolve(repo, base), resolve(repo, head)

    pairs = [p for p in pair_functions(repo, base_sha, head_sha) if _selected(p, cfg, fn_pattern)]
    results: dict[str, FunctionResult] = {}
    candidates: list[FunctionPair] = []
    for pair in pairs:
        if pair.status in _NO_VERDICT_STATUSES:
            results[pair.id] = FunctionResult(pair=pair, verdict=None)
        else:
            candidates.append(pair)

    candidates.sort(key=lambda p: (-p.complexity, p.id))
    for pair in candidates[cfg.max_functions:]:
        results[pair.id] = _unverifiable(
            pair, Reason.BUDGET_EXHAUSTED, f"over the cap of {cfg.max_functions} functions per run"
        )

    runnable: list[tuple[FunctionPair, PurityReport, object]] = []
    for pair in candidates[: cfg.max_functions]:
        outcome = _precheck(pair, cfg, repo, base_sha, head_sha)
        if isinstance(outcome, FunctionResult):
            results[pair.id] = outcome
        else:
            runnable.append((pair, *outcome))

    if runnable:
        with worktrees(repo, base_sha, head_sha) as (base_root, head_root):
            with WorkerPool(
                base_root,
                head_root,
                sandbox=cfg.worker_sandbox,
                mem_limit_mb=cfg.worker_mem_limit_mb,
            ) as pool:
                for pair, purity, plan in runnable:
                    if time.monotonic() - t0 > cfg.job_budget_s:
                        results[pair.id] = _unverifiable(
                            pair, Reason.BUDGET_EXHAUSTED, f"job budget of {cfg.job_budget_s:g} s used up"
                        )
                        continue
                    if not isinstance(plan, StrategyPlan):
                        ctx = gather_context(repo, base_sha, pair)
                        key = cache_key(ctx)
                        probe_seed = seed_for(key)
                        overrides = cfg.strategies.get(pair.id, {})
                        say(f"synthesizing {pair.id}")
                        outcome = synthesize(
                            pair, ctx, overrides,
                            client=chat,
                            probe_fn=lambda p, _pair=pair, _seed=probe_seed: probe(
                                _pair, p, pool.old, cfg, _seed
                            ),
                            cache_dir=repo / cfg.cache_dir / "strategies",
                            cfg=cfg,
                        )
                        state = "cache hit" if outcome.cache_hit else "cache miss"
                        say(f"  strategy {state} in {outcome.elapsed_s:.2f} s")
                        if any(record.probe is not None for record in outcome.rounds):
                            pool.old.restart()
                        if isinstance(outcome.result, NoStrategy):
                            detail = outcome.result.detail
                            if chat is None and not outcome.cache_hit:
                                detail = f"{detail}; set FIREWORKS_API_KEY to synthesize a strategy"
                            results[pair.id] = _unverifiable(
                                pair, Reason.NO_STRATEGY, detail, purity=purity
                            )
                            continue
                        plan = outcome.result
                    say(f"running {pair.id}")
                    started = time.monotonic()
                    result = run_function(pair, plan, pool.old, pool.new, pool.old2, cfg, seed, purity)
                    results[pair.id] = replace(result, elapsed_s=time.monotonic() - started)
                    say(f"  {result.verdict.value if result.verdict else '-'} {result.reason.value if result.reason else ''}")

    ordered = tuple(results[k] for k in sorted(results))
    return Receipt(
        repo=repo_name(repo),
        base_sha=base_sha,
        head_sha=head_sha,
        seed=seed,
        config=cfg,
        results=ordered,
        started_at=started_at,
        elapsed_s=time.monotonic() - t0,
    )

"""Strategy synthesis with the fast model and the coverage-guided repair loop
(docs/CONTRACTS.md section 11). Builder A owns this file."""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from seam_diff.llm import ChatClient, LLMError, Reply
from seam_diff.model import Config, FunctionPair, Strategy
from seam_diff.probe import ProbeResult
from seam_diff.strategy import (
    NoStrategy,
    StrategyError,
    StrategyPlan,
    _find_function,
    build_plan,
    validate_expr,
)

PROMPT_VERSION = "seam-strategy-v1"

MAX_TOKENS = 2048
TEMPERATURE = 0.0
TIMEOUT_S = 30.0

_SYSTEM_PROMPT = """You write Hypothesis strategy expressions for the parameters of a Python function.

Reply with ONE JSON object and nothing else: each key is a parameter name and each value is a strategy expression string. Keep each expression under 300 characters.

Goal: inputs that make the function raise count as rejected and are wasted. About 90% of drawn inputs should be ones the function accepts, in the formats the docstring, call sites and tests show, plus a few edge cases. Aim for under 50% rejected while still reaching every branch. Do not mix in wrong types unless the function checks types.

Allowed in expressions:
- st.<name>(...) calls and strategy methods .map, .filter, .flatmap
- literals, lambdas, comprehensions, conditional expressions (a if c else b), subscripts and slices
- f-strings, and methods on drawn values such as .isoformat(), .join(), .upper(), .strip(), .lower(), .split()
- the callables date, time, datetime, timedelta, for example st.dates().map(lambda d: d.isoformat())
- arithmetic (+ - * / // % ** | & ^), unary (+ - ~ not), boolean (and or), comparisons (== != < <= > >= is is not in not in); multiply only by a constant at most 1000
- builtins: int float str bool bytes list tuple dict set frozenset len abs min max sorted range chr ord
- None True False
No imports, no def, no prose, no code fences.

Keep strategies bounded so 200 examples stay fast: collections max_size about 20, text max_size about 40.

Example, for a made-up function:
def pair_key(city, year):
    # key like 'paris-2024' from a city name and a year from 1900 to 2100
    return f"{city.strip().lower()}-{year}"
Reply: {"city": "st.text(alphabet='abcXYZ ', min_size=1, max_size=10)", "year": "st.integers(1900, 2100)"}
"""


@dataclass(frozen=True)
class SynthContext:
    signature: str  # "def f(a, b=2, *, c=None):" rendered from the base AST, no body
    old_src: str  # the base function source (pair.old_src)
    docstring: str | None
    call_sites: tuple[str, ...] = ()  # up to 3, "path:line: <source line>", from non-test files at base
    test_usages: tuple[str, ...] = ()  # up to 3, same shape, from test files at base


@dataclass(frozen=True)
class RoundRecord:
    round: int  # 0 is the first ask, 1..cfg.synth_rounds are repairs
    exprs: dict[str, str] | None  # parsed param -> expression, None when the reply did not parse
    error: str | None  # parse, validation or build error fed back to the model
    probe: ProbeResult | None
    latency_s: float  # model call wall time


@dataclass(frozen=True)
class SynthOutcome:
    result: StrategyPlan | NoStrategy
    rounds: tuple[RoundRecord, ...]  # empty on a cache hit
    cache_hit: bool
    elapsed_s: float  # total wall time, model calls plus probes


def _base_func(pair: FunctionPair):
    if not pair.old_src:
        return None
    try:
        tree = ast.parse(pair.old_src)
    except SyntaxError:
        return None
    return _find_function(tree, pair.qualname)


def _needed_params(pair: FunctionPair) -> list[str] | None:
    func = _base_func(pair)
    if func is None:
        return None
    args = func.args
    return [p.arg for p in [*args.posonlyargs, *args.args, *args.kwonlyargs]]


def _render_signature(func) -> str:
    clone = copy.deepcopy(func)
    clone.decorator_list = []
    clone.body = []
    return ast.unparse(clone).strip()


def _git_grep(repo: Path, base_sha: str, name: str) -> list[tuple[str, str, str]]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "grep", "-n", "-w", name, base_sha, "--", "*.py"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return []
    if proc.returncode not in (0, 1):
        return []
    found: list[tuple[str, str, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split(":", 3)
        if len(parts) == 4:
            found.append((parts[1], parts[2], parts[3]))
    return found


def _is_test_path(path: str) -> bool:
    parts = path.split("/")
    if any(part in ("test", "tests") for part in parts[:-1]):
        return True
    name = parts[-1]
    return (name.startswith("test_") and name.endswith(".py")) or name.endswith("_test.py")


def gather_context(repo: Path, base_sha: str, pair: FunctionPair) -> SynthContext:
    func = _base_func(pair)
    if func is None:
        signature = (pair.old_src or "").strip()
        docstring = None
        name = pair.qualname.split(".")[-1]
    else:
        signature = _render_signature(func)
        docstring = ast.get_docstring(func)
        name = func.name
    call_sites: list[str] = []
    test_usages: list[str] = []
    def_re = re.compile(rf"^(?:async\s+)?def\s+{re.escape(name)}\b")
    import_re = re.compile(r"^(?:import\b|from\s+\S+\s+import\b)")
    for path, lineno, content in _git_grep(repo, base_sha, name):
        stripped = content.strip()
        if def_re.match(stripped) or stripped.startswith("#") or import_re.match(stripped):
            continue
        entry = f"{path}:{lineno}: {stripped}"
        if _is_test_path(path):
            if len(test_usages) < 3:
                test_usages.append(entry)
        else:
            if len(call_sites) < 3:
                call_sites.append(entry)
        if len(call_sites) >= 3 and len(test_usages) >= 3:
            break
    return SynthContext(
        signature=signature,
        old_src=pair.old_src or "",
        docstring=docstring,
        call_sites=tuple(call_sites),
        test_usages=tuple(test_usages),
    )


def cache_key(ctx: SynthContext) -> str:
    payload = f"{PROMPT_VERSION}\0{ctx.signature}\0{ctx.old_src}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def seed_for(key: str) -> int:
    return int(key[:8], 16)


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"```[A-Za-z0-9_-]*")


def _strip_reply(text: str) -> str:
    cleaned = _THINK_RE.sub("", text)
    return _FENCE_RE.sub("", cleaned)


def _balanced_object(text: str, start: int) -> str | None:
    depth = 0
    quote: str | None = None
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if quote is not None:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def _extract_json_object(text: str) -> dict[str, str] | None:
    cleaned = _strip_reply(text)
    pos = 0
    while True:
        start = cleaned.find("{", pos)
        if start < 0:
            return None
        candidate = _balanced_object(cleaned, start)
        if candidate is not None:
            try:
                data = json.loads(candidate)
            except (ValueError, RecursionError, MemoryError):
                data = None
            if isinstance(data, dict) and all(
                isinstance(k, str) and isinstance(v, str) for k, v in data.items()
            ):
                return data
        pos = start + 1


def _extract_dict_literal(text: str) -> dict[str, str] | None:
    cleaned = _strip_reply(text)
    pos = 0
    while True:
        start = cleaned.find("{", pos)
        if start < 0:
            return None
        candidate = _balanced_object(cleaned, start)
        if candidate is not None:
            try:
                tree = ast.parse(candidate, mode="eval")
            except (SyntaxError, RecursionError, MemoryError, ValueError):
                tree = None
            if tree is not None and isinstance(tree.body, ast.Dict):
                data: dict[str, str] = {}
                ok = True
                try:
                    for key, value in zip(tree.body.keys, tree.body.values):
                        if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                            ok = False
                            break
                        data[key.value] = ast.unparse(value)
                except (RecursionError, MemoryError):
                    ok = False
                if ok:
                    return data
        pos = start + 1


def _has_unclosed_brace(text: str) -> bool:
    cleaned = _strip_reply(text)
    pos = 0
    while True:
        start = cleaned.find("{", pos)
        if start < 0:
            return False
        if _balanced_object(cleaned, start) is None:
            return True
        pos = start + 1


def _parse_reply(text: str, params: list[str], overrides: dict[str, str]) -> tuple[dict[str, str] | None, str | None]:
    if not _strip_reply(text).strip():
        return None, "empty reply"
    data = _extract_json_object(text)
    if data is None:
        data = _extract_dict_literal(text)
        if data is None:
            if _has_unclosed_brace(text):
                return None, "reply cut off"
            return None, "reply does not contain a JSON object"
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
        return None, "reply must be a JSON object mapping parameter names to strategy expression strings"
    missing = [p for p in params if p not in overrides and p not in data]
    extra = [k for k in data if k not in params]
    if missing:
        return data, f"missing parameter(s): {', '.join(missing)}"
    if extra:
        return data, f"unknown parameter(s): {', '.join(extra)}"
    return data, None


def _context_prompt(ctx: SynthContext, pair: FunctionPair, params: list[str],
                    overrides: dict[str, str]) -> str:
    lines = [
        f"Function: {pair.qualname} in {pair.path}",
        "",
        "Signature:",
        ctx.signature,
        "",
        "Source:",
        ctx.old_src,
        "",
        "Docstring:",
        ctx.docstring if ctx.docstring else "(none)",
        "",
        "Call sites at the base commit:",
        *(ctx.call_sites or ("(none)",)),
        "",
        "Test usages at the base commit:",
        *(ctx.test_usages or ("(none)",)),
        "",
        f"Parameters to map: {', '.join(params)}",
    ]
    if overrides:
        fixed = ", ".join(f"{k} = {v}" for k, v in overrides.items())
        lines += ["", f"These parameters already have user overrides and may be omitted: {fixed}"]
    lines += ["", "Return the JSON object now."]
    return "\n".join(lines)


def _feedback_prompt(previous: str, record: RoundRecord) -> str:
    lines = ["Previous reply:", previous.strip(), ""]
    if record.error:
        lines.append(f"Error: {record.error}")
    probe = record.probe
    if probe is not None:
        if probe.error:
            lines.append(f"Probe error: {probe.error}")
        lines.append(
            f"Rejection rate: {probe.rejection_rate:.3f} "
            f"({probe.rejected} of {probe.inputs_run} inputs raised; target is under 0.500, i.e. 50%)"
        )
        coverage = probe.branch_pct if probe.branch_pct is not None else 100.0
        lines.append(f"Branch coverage: {coverage:.1f}%")
        if probe.unreached:
            lines.append("Unreached branches (reach these with inputs the function accepts):")
            for branch in probe.unreached:
                lines.append(f"line {branch.line}: {branch.cond}")
        if probe.rejected_samples:
            lines.append("Rejected samples (avoid inputs like these):")
            lines.extend(probe.rejected_samples)
    lines += ["", "Return a corrected JSON object mapping each parameter to a strategy expression."]
    return "\n".join(lines)


def _with_info(plan: StrategyPlan, info: Strategy) -> StrategyPlan:
    out = StrategyPlan(info=info)
    object.__setattr__(out, "_builder", getattr(plan, "_builder", None))
    return out


def _read_cache(path: Path, key: str) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError, MemoryError):
        return None
    if not isinstance(data, dict) or data.get("schema") != 1 or data.get("key") != key:
        return None
    return data


def _write_cache(path: Path, entry: dict) -> None:
    tmp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(entry, f, sort_keys=True)
            f.write("\n")
        os.replace(tmp_name, path)
    except OSError:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    except BaseException:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def _synthesized_plan(pair: FunctionPair, exprs: dict[str, str], overrides: dict[str, str],
                      key: str, model: str | None, rounds: int,
                      rejection_rate: float | None) -> StrategyPlan | NoStrategy:
    plan = build_plan(pair, {**exprs, **overrides})
    if isinstance(plan, NoStrategy):
        return plan
    source = "mixed" if overrides else "model"
    info = Strategy(
        source=source,
        expr=plan.info.expr,
        model=model,
        rounds=rounds,
        rejection_rate=rejection_rate,
        cache_key=key,
    )
    return _with_info(plan, info)


def _cache_lookup(pair: FunctionPair, entry: dict, overrides: dict[str, str],
                  key: str, params: list[str]) -> StrategyPlan | NoStrategy | None:
    exprs = entry.get("exprs")
    if exprs is None:
        detail = entry.get("detail")
        if not isinstance(detail, str) or not detail:
            detail = "strategy synthesis failed"
        return NoStrategy(detail)
    if not isinstance(exprs, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in exprs.items()
    ):
        return None
    if any(p not in exprs for p in params if p not in overrides) or any(k not in params for k in exprs):
        return None
    for expr in exprs.values():
        try:
            validate_expr(expr)
        except StrategyError:
            return None
    model = entry.get("model")
    model = model if isinstance(model, str) else None
    rounds = entry.get("rounds")
    rounds = rounds if isinstance(rounds, int) and not isinstance(rounds, bool) else 0
    rejection_rate = entry.get("rejection_rate")
    if not isinstance(rejection_rate, (int, float)) or isinstance(rejection_rate, bool):
        rejection_rate = None
    plan = _synthesized_plan(pair, exprs, overrides, key, model, rounds, rejection_rate)
    if isinstance(plan, NoStrategy):
        return None
    return plan


def synthesize(pair: FunctionPair, ctx: SynthContext, overrides: dict[str, str], *,
               client: ChatClient | None, probe_fn: Callable[[StrategyPlan], ProbeResult],
               cache_dir: Path, cfg: Config) -> SynthOutcome:
    started = time.monotonic()
    key = cache_key(ctx)
    params = _needed_params(pair)
    if params is None:
        base = build_plan(pair, overrides or {})
        return SynthOutcome(result=base, rounds=(), cache_hit=False, elapsed_s=time.monotonic() - started)
    used_overrides = {k: v for k, v in (overrides or {}).items() if k in params}
    entry_path = Path(cache_dir) / f"{key}.json"

    entry = _read_cache(entry_path, key)
    if entry is not None:
        hit = _cache_lookup(pair, entry, used_overrides, key, params)
        if hit is not None:
            return SynthOutcome(result=hit, rounds=(), cache_hit=True, elapsed_s=time.monotonic() - started)

    if client is None:
        base = build_plan(pair, used_overrides)
        detail = base.detail if isinstance(base, NoStrategy) else "strategy synthesis needs a model client"
        return SynthOutcome(result=NoStrategy(detail), rounds=(), cache_hit=False,
                            elapsed_s=time.monotonic() - started)

    messages: list[dict] = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": _context_prompt(ctx, pair, params, used_overrides)},
    ]
    records: list[RoundRecord] = []
    round_models: dict[int, str | None] = {}
    last_model: str | None = None
    best_coverage: float | None = None
    max_round = max(0, cfg.synth_rounds)

    for round_index in range(max_round + 1):
        call_started = time.monotonic()
        reply: Reply | None = None
        error: str | None = None
        try:
            reply = client.chat(messages, max_tokens=MAX_TOKENS, temperature=TEMPERATURE,
                                timeout_s=TIMEOUT_S, reasoning_effort=cfg.synth_reasoning_effort)
        except LLMError as exc:
            error = f"model call failed: {exc}"
        except Exception as exc:
            error = f"model call failed: {type(exc).__name__}: {exc}"
        latency = time.monotonic() - call_started

        if reply is None:
            record = RoundRecord(round=round_index, exprs=None, error=error, probe=None, latency_s=latency)
            records.append(record)
            continue

        round_models[round_index] = reply.model
        last_model = reply.model
        exprs, parse_error = _parse_reply(reply.text, params, used_overrides)
        if parse_error is not None:
            record = RoundRecord(round=round_index, exprs=exprs, error=parse_error, probe=None,
                                 latency_s=latency)
            records.append(record)
            previous = json.dumps(exprs) if exprs is not None else reply.text
            messages = [*messages, {"role": "assistant", "content": reply.text},
                        {"role": "user", "content": _feedback_prompt(previous, record)}]
            continue

        validation_error: str | None = None
        for pname, expr in exprs.items():
            try:
                validate_expr(expr)
            except StrategyError as exc:
                validation_error = f"parameter {pname!r}: {exc}"
                break
        plan: StrategyPlan | NoStrategy | None = None
        if validation_error is None:
            plan = build_plan(pair, {**exprs, **used_overrides})
            if isinstance(plan, NoStrategy):
                validation_error = plan.detail
        if validation_error is not None or not isinstance(plan, StrategyPlan):
            error_text = validation_error or "strategy plan could not be built"
            record = RoundRecord(round=round_index, exprs=exprs, error=error_text, probe=None,
                                 latency_s=latency)
            records.append(record)
            messages = [*messages, {"role": "assistant", "content": reply.text},
                        {"role": "user", "content": _feedback_prompt(json.dumps(exprs), record)}]
            continue

        probe_result = probe_fn(plan)
        record = RoundRecord(round=round_index, exprs=exprs, error=None, probe=probe_result,
                             latency_s=latency)
        records.append(record)
        if probe_result.error is None:
            valid = probe_result.rejection_rate < 0.5
            if valid:
                coverage = probe_result.branch_pct if probe_result.branch_pct is not None else 100.0
                stop = coverage >= 90.0 or (
                    best_coverage is not None and coverage - best_coverage < 2.0
                )
                if best_coverage is None or coverage > best_coverage:
                    best_coverage = coverage
                if stop:
                    break
        if round_index < max_round:
            messages = [*messages, {"role": "assistant", "content": reply.text},
                        {"role": "user", "content": _feedback_prompt(json.dumps(exprs), record)}]

    probed = [r for r in records
              if r.error is None and r.probe is not None and r.probe.error is None]
    valid_rounds = [r for r in probed if r.probe.rejection_rate < 0.5]
    chosen: RoundRecord | None = None
    if valid_rounds:
        chosen = max(
            valid_rounds,
            key=lambda r: (
                r.probe.branch_pct if r.probe.branch_pct is not None else 100.0,
                -r.probe.rejection_rate,
                -r.round,
            ),
        )
    elif probed:
        chosen = min(probed, key=lambda r: (r.probe.rejection_rate, r.round))

    rounds_used = max(0, len(records) - 1)

    if chosen is None:
        last_error: str | None = None
        for r in records:
            if r.error:
                last_error = r.error
            elif r.probe is not None and r.probe.error:
                last_error = r.probe.error
        detail = f"strategy synthesis failed: {last_error}" if last_error else "strategy synthesis failed"
        _write_cache(entry_path, {
            "schema": 1,
            "key": key,
            "exprs": None,
            "detail": detail,
            "model": last_model,
            "rounds": rounds_used,
            "rejection_rate": None,
            "branch_pct": None,
        })
        return SynthOutcome(result=NoStrategy(detail), rounds=tuple(records), cache_hit=False,
                            elapsed_s=time.monotonic() - started)

    exprs = chosen.exprs or {}
    model_id = round_models.get(chosen.round) or last_model
    rejection_rate = chosen.probe.rejection_rate
    _write_cache(entry_path, {
        "schema": 1,
        "key": key,
        "exprs": exprs,
        "detail": None,
        "model": model_id,
        "rounds": rounds_used,
        "rejection_rate": rejection_rate,
        "branch_pct": chosen.probe.branch_pct,
    })
    result = _synthesized_plan(pair, exprs, used_overrides, key, model_id, rounds_used, rejection_rate)
    return SynthOutcome(result=result, rounds=tuple(records), cache_hit=False,
                        elapsed_s=time.monotonic() - started)

"""Ground-truth oracle for the mutant sweep. It shares only input generation with Seam.

    python tools/oracle.py < job.json    # prints one JSON line

The job is {old_src, new_src, function, strategy, examples, seeds, timeout_s}. Both modules are exec'd
in this process. Each job runs up to two passes over the same pair: the fixture pass builds inputs from
the job's strategy overrides, exactly as Seam does; when any override is present an unrestricted pass
follows that derives inputs from the annotations alone (seam_diff.strategy.build_plan(pair, {})), and is
skipped when that yields NoStrategy. The first pass to find a difference wins and names itself in the
result, so a difference that only shows up without the overrides is reported instead of silently
dropped. Each generated input is deep-copied per side and called on a thread with a timeout.
Outcomes are compared with this file's own canonical form, not seam_diff.normalize or seam_diff.compare: kind
(return, raise, timeout), exact exception class, return value, and the arguments after the call.
Generators are drained up to 1001 items. Exception messages are ignored, as Seam ignores them by default.

Result: {"outcome": "difference", "pass": "fixture" or "unrestricted", "input": ..., "old": ...,
"new": ...} at the first differing input, {"outcome": "no_difference", "examples": N}, or
{"outcome": "error", "detail": ...}. When a call hangs the process exits right after printing, because
the stuck thread cannot be stopped.
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import sys
import threading
import types
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

GEN_LIMIT = 1001
_ADDR = re.compile(r" at 0x[0-9a-fA-F]+")


class _Found(Exception):
    def __init__(self, record: dict) -> None:
        super().__init__("difference")
        self.record = record


def canon(value: Any, depth: int = 0) -> Any:
    """A JSON-able form where equal Python behavior gives equal output and type changes show."""
    if depth > 50:
        return ["deep", type(value).__qualname__]
    d = depth + 1
    tname = type(value).__qualname__
    if value is None or isinstance(value, (bool, str, bytes)):
        return [tname, repr(value)]
    if isinstance(value, int):
        return [tname, str(value)]
    if isinstance(value, float):
        if math.isnan(value):
            return [tname, "nan"]
        return [tname, repr(value)]  # repr keeps -0.0 apart from 0.0
    if isinstance(value, complex):
        return [tname, canon(value.real, d), canon(value.imag, d)]
    if isinstance(value, (list, tuple)):
        return [tname, [canon(v, d) for v in value]]
    if isinstance(value, (set, frozenset)):
        return [tname, sorted((canon(v, d) for v in value), key=json.dumps)]
    if isinstance(value, dict):
        items = [[canon(k, d), canon(v, d)] for k, v in value.items()]
        return [tname, sorted(items, key=json.dumps)]
    if isinstance(value, types.GeneratorType) or (hasattr(value, "__next__") and hasattr(value, "__iter__")):
        items: list = []
        end: Any = "open"
        try:
            for item in value:
                items.append(canon(item, d))
                if len(items) >= GEN_LIMIT:
                    break
            else:
                end = "exhausted"
        except KeyboardInterrupt:
            raise
        except BaseException as exc:  # noqa: BLE001 - the raise is part of the behavior
            end = ["raise", type(exc).__qualname__]
        return ["iter", tname, items, end]
    if isinstance(value, BaseException):
        return ["exc", tname, [canon(a, d) for a in value.args]]
    if hasattr(value, "__dict__") and not isinstance(value, type):
        return ["obj", tname, sorted([[k, canon(v, d)] for k, v in vars(value).items()], key=json.dumps)]
    try:
        text = repr(value)
    except Exception as exc:  # noqa: BLE001 - a broken __repr__ is still a comparable fact
        text = f"<repr raised {type(exc).__qualname__}>"
    return ["repr", tname, _ADDR.sub("", text)]


def _load(src: str, name: str) -> dict:
    module = types.ModuleType(name)
    sys.modules[name] = module
    exec(compile(src, f"<{name}>", "exec"), module.__dict__)  # noqa: S102 - synthetic fixtures only
    return module.__dict__


def _resolve(ns: dict, dotted: str) -> Any:
    obj: Any = None
    for i, part in enumerate(dotted.split(".")):
        obj = ns[part] if i == 0 else getattr(obj, part)
    return obj


def _observe(fn: Any, args: tuple, kwargs: dict, timeout_s: float) -> list:
    box: dict = {}

    def run() -> None:
        try:
            value = fn(*args, **kwargs)
            box["obs"] = ["return", canon(value), canon([list(args), kwargs])]
        except KeyboardInterrupt:
            raise
        except BaseException as exc:  # noqa: BLE001 - SystemExit and friends are behavior too
            box["obs"] = ["raise", type(exc).__qualname__, canon([list(args), kwargs])]

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout_s)
    if thread.is_alive():
        return ["timeout"]
    return box["obs"]


def _probe_pass(old_fn: Any, new_fn: Any, plan: Any, timeout_s: float, examples: int,
                seeds: list, pass_name: str) -> dict | None:
    """Run one seeded pass over the pair; return the first-difference record, or None."""
    from hypothesis import HealthCheck, Phase, given, seed, settings

    for s in seeds:
        @seed(s)
        @settings(max_examples=examples, database=None, deadline=None, derandomize=False,
                  phases=[Phase.generate], suppress_health_check=list(HealthCheck), report_multiple_bugs=False)
        @given(plan.hypothesis())
        def probe(call: Any) -> None:
            old_args, old_kwargs = copy.deepcopy((call.args, call.kwargs))
            new_args, new_kwargs = copy.deepcopy((call.args, call.kwargs))
            shown = _ADDR.sub("", repr((call.args, call.kwargs)))
            old = _observe(old_fn, old_args, old_kwargs, timeout_s)
            if old[0] == "timeout":
                raise _Found({"outcome": "error", "detail": f"base hangs on {shown}", "pass": pass_name})
            new = _observe(new_fn, new_args, new_kwargs, timeout_s)
            if old != new:
                raise _Found({"outcome": "difference", "pass": pass_name, "seed": s,
                              "input": shown, "old": old, "new": new})

        try:
            probe()
        except _Found as found:
            return found.record
    return None


def run_job(job: dict) -> dict:
    from seam_diff.model import FunctionPair
    from seam_diff.strategy import NoStrategy, build_plan

    old_ns = _load(job["old_src"], "seam_oracle_old")
    new_ns = _load(job["new_src"], "seam_oracle_new")
    old_fn = _resolve(old_ns, job["function"])
    new_fn = _resolve(new_ns, job["function"])
    pair = FunctionPair(
        id=f"oracle::{job['function']}", path="oracle.py", old_path="oracle.py", qualname=job["function"],
        old_src=job["old_src"], new_src=job["new_src"], old_span=None, new_span=None,
        status="modified", signature_compat=None, callable_kind="function", complexity=1,
    )
    timeout_s = float(job.get("timeout_s", 2.0))
    examples = int(job["examples"])

    overrides = job.get("strategy") or {}
    passes = [("fixture", overrides)]
    if overrides:
        passes.append(("unrestricted", {}))
    ran = 0
    for pass_name, plan_overrides in passes:
        plan = build_plan(pair, plan_overrides)
        if isinstance(plan, NoStrategy):
            if pass_name == "fixture":
                return {"outcome": "error", "detail": f"no strategy: {plan.detail}"}
            continue
        ran += 1
        record = _probe_pass(old_fn, new_fn, plan, timeout_s, examples, job["seeds"], pass_name)
        if record is not None:
            return record
    return {"outcome": "no_difference", "examples": examples * len(job["seeds"]) * ran}


def main() -> int:
    job = json.loads(sys.stdin.read())
    try:
        result = run_job(job)
    except Exception as exc:  # noqa: BLE001 - reported to the sweep as an unclassified mutant
        result = {"outcome": "error", "detail": f"{type(exc).__name__}: {exc}"}
    sys.stdout.write(json.dumps(result, default=repr) + "\n")
    sys.stdout.flush()
    os._exit(0)  # a hung call thread would otherwise keep the process alive


if __name__ == "__main__":
    sys.exit(main())

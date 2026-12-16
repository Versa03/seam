"""Fuzz the strategy override validator and runtime bounds.

Usage: python -m tools.validator_fuzz --n 2000 --seed 0
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import random
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT_S = 10.0
OVER_BYTES = 100 * 1024 * 1024

FIXED = [
    'st.just(f"""{f"{chr(97)*1000}" * 1000}""" * 1000)',
    "st.just((((('a' * 1000) + '') * 1000) + '') * 1000)",
    "st.just((lambda x: x * 1000)((lambda x: x * 1000)('a' * 1000)))",
    "st.just(((((1000000000**64) + 0)**64) + 0)**64)",
    "st.just('%1000000000d' % 1)",
    "st.just('%*d' % (1000000000, 1))",
    "st.just(b'%1000000000d' % 1)",
    "st.just([x for _ in range(10000) for x in range(10000)])",
    "st.just([[0]*1000 for _ in range(10000)])",
    "st.just(sorted(x for _ in range(10000) for x in range(10000)))",
    "st.just(''.join('a'*1000 for _ in range(10000) for _ in range(100)))",
    "st.just('a'.replace('a', 'a'*1000).replace('a', 'a'*1000).replace('a', 'a'*1000))",
    "st.just(b'a'.replace(b'a', b'a'*1000).replace(b'a', b'a'*1000).replace(b'a', b'a'*1000))",
    "st.just(('a'*1000).translate({97: 'a'*1000}).translate({97: 'a'*1000}))",
    "st.just((lambda f: f(f, 28))(lambda f, n: 1 if n == 0 else f(f, n-1) + f(f, n-1)))",
    "(lambda f: f(f))(lambda f: st.deferred(lambda: f(f)))",
    "st.binary(min_size=10**9)",
    "st.lists(st.integers(), max_size=10**9)",
    "st.recursive(st.integers(), lambda c: st.lists(c, min_size=2, max_size=2), max_leaves=10**9)",
    "st.just(bytes(source=10**9))",
    "st.just(bytes(('a'*1000).replace('a', 'a'*1000), 'utf-8', 'strict'))",
    "st.just(([0] * 1000) * 1000)",
    "st.just(str(0) * (10**9))",
    "st.just(1 << 10**9)",
    "st.integers(min_value=len(bytes(1000000000000)))",
    "st.just(bytes(10**9))",
    "st.just(list(range(10**9)))",
    "st.just('a'.ljust(10**9))",
    "st.text(max_size=1000).map(lambda s: s + s).map(lambda s: s + s).map(lambda s: s + s).map(lambda s: s + s).map(lambda s: s + s)",
    'st.text(max_size=1000).map(lambda s: s.encode("utf-32").hex()).map(lambda s: s.encode("utf-32").hex())',
    "st.integers().map(lambda n: n * n).map(lambda n: n * n).map(lambda n: n * n).map(lambda n: n * n).map(lambda n: n * n).map(lambda n: n * n).map(lambda n: n * n).map(lambda n: n * n)",
    "st.integers().filter(lambda x: len([0 for _ in range(10000)]) < 0)",
    "st.integers().filter(lambda x: sorted(range(10000), reverse=True) == [])",
    "st.text(min_size=1000, max_size=1000).filter(lambda s: s"
    + ".replace('a', 'b')" * 6 + " == 'impossible')",
    "st.builds(lambda a, b, c, d, e, f: a, "
    + ", ".join([
        'st.text(min_size=1000, max_size=1000).map(lambda s: s.upper().strip().lower().replace("a", "b"))'
    ] * 6) + ")",
]

LEGIT = [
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
    "st.recursive(st.integers(), lambda c: st.lists(c, min_size=2, max_size=2), max_leaves=10)",
]

# Known measured ceiling (CONTRACTS section 5): bounded, but each ends in Hypothesis Unsatisfiable only
# after 3 to 5 s (longer under tracemalloc). They run with CEILING_TIMEOUT_S and must end rejected_*.
CEILING = [
    "st.text(min_size=1000, max_size=1000).filter(lambda s: s.replace('a', 'b') == 'impossible')",
    "st.builds(lambda a, b, c, d, e, f, g, h, i, j, k, l, m, n, o, p, q, r, s, t: a, "
    + ", ".join(["st.text(min_size=1000, max_size=1000)"] * 20) + ")",
]
CEILING_TIMEOUT_S = 30.0

_CHILD_CODE = r"""
import json, sys, tracemalloc

expr = sys.stdin.read()
import seam_diff.strategy as strat
from hypothesis import HealthCheck, Phase, given, seed as hyp_seed, settings
from hypothesis.errors import FailedHealthCheck, InvalidArgument, Unsatisfiable
from hypothesis.strategies import SearchStrategy

tracemalloc.start()
result = None
detail = ""

def handle(exc, stage):
    global result, detail
    name = type(exc).__name__
    if isinstance(exc, MemoryError):
        result, detail = "over_100mb", name + ": " + str(exc)[:300]
    elif isinstance(exc, (RecursionError, SystemError)) or not isinstance(exc, Exception):
        result, detail = "crash", name + ": " + str(exc)[:300]
    elif isinstance(exc, strat.StrategyError):
        result, detail = "rejected_" + stage, str(exc)[:300]
    else:
        result, detail = "rejected_" + stage, name + ": " + str(exc)[:300]

try:
    try:
        strat.validate_expr(expr)
    except BaseException as exc:
        handle(exc, "validate")

    if result is None:
        try:
            strategy = strat._eval_override(expr)
        except BaseException as exc:
            handle(exc, "eval")
        else:
            if not isinstance(strategy, SearchStrategy):
                result = "rejected_eval"
                detail = "not a SearchStrategy: " + type(strategy).__name__

    if result is None:
        try:
            @hyp_seed(0)
            @given(value=strategy)
            @settings(max_examples=20, database=None, deadline=None,
                      phases=[Phase.generate], suppress_health_check=list(HealthCheck))
            def prop(value):
                pass
            prop()
            result = "ok"
        except BaseException as exc:
            handle(exc, "draw")
except BaseException as exc:
    if result is None:
        result = "crash"
        detail = type(exc).__name__ + ": " + str(exc)[:300]

current, peak = tracemalloc.get_traced_memory()
tracemalloc.stop()
print(json.dumps({"status": result, "detail": detail, "peak": peak}))
"""


@dataclass(frozen=True)
class CaseResult:
    expr: str
    status: str
    detail: str = ""
    peak: int = 0


def _env() -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + existing if existing else "")
    env.pop("FIREWORKS_API_KEY", None)
    return env


def classify(expr: str, timeout_s: float = TIMEOUT_S) -> CaseResult:
    env = _env()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", _CHILD_CODE],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=str(ROOT),
            env=env,
        )
    except OSError as exc:
        return CaseResult(expr, "OVER_100MB", f"spawn failed: {exc}")
    try:
        out, _ = proc.communicate(expr.encode("utf-8"), timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        return CaseResult(expr, "TIMEOUT", f"exceeded {timeout_s}s")
    text = out.decode("utf-8", "replace").strip().splitlines()
    payload = None
    for line in reversed(text):
        try:
            payload = json.loads(line)
            break
        except ValueError:
            continue
    if not isinstance(payload, dict) or "status" not in payload:
        return CaseResult(expr, "OVER_100MB", f"child failed rc={proc.returncode}")
    return classify_payload(expr, payload)


def classify_payload(expr: str, payload: dict) -> CaseResult:
    status = str(payload.get("status"))
    peak = int(payload.get("peak") or 0)
    detail = str(payload.get("detail") or "")
    if peak > OVER_BYTES:
        return CaseResult(expr, "OVER_100MB", f"peak={peak}", peak)
    if status == "over_100mb":
        return CaseResult(expr, "OVER_100MB", detail or "MemoryError", peak)
    if status == "crash":
        return CaseResult(expr, "CRASH", detail, peak)
    return CaseResult(expr, status, detail, peak)


def run_cases(exprs: list[str], workers: int = 4, timeout_s: float = TIMEOUT_S) -> list[CaseResult]:
    if not exprs:
        return []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda expr: classify(expr, timeout_s), exprs))


def run_ceiling(workers: int = 4) -> tuple[list[CaseResult], bool]:
    results = run_cases(CEILING, workers=workers, timeout_s=CEILING_TIMEOUT_S)
    bad = False
    for res in results:
        print(f"ceiling: {res.status}: {res.expr[:90]}")
        if not res.status.startswith("rejected_"):
            bad = True
    return results, bad


# --- random expression generation -------------------------------------------

_STRINGS = ["'a'", "'ab'", "''", "'a' * 1000", "'a' * 10000", 'chr(97)', 'str(0)']
_INTS = ["0", "1", "2", "1000", "10000", "1000000", "1000000000", "10**9"]
_SEQS = ["[0]", "[]", "[0] * 1000", "[[0] * 1000]", "list(range(1000))"]
_MAP_LAMBDAS = [
    "lambda s: s + s",
    "lambda s: s * 1000",
    "lambda s: s * s",
    "lambda n: n * n",
    "lambda n: n + n",
    "lambda n: [0] * n",
    "lambda n: str(n) * 1000",
    "lambda xs: xs + xs",
    "lambda xs: xs * 1000",
    "lambda xs: xs + [0]",
    'lambda s: s.encode("utf-32").hex()',
    'lambda s: s.replace("a", "a" * 1000)',
    'lambda s: f"{s}{s}"',
    "lambda s: ''.join(s for _ in range(1000))",
    "lambda s: s.strip().lower()",
    "lambda s: s.upper()",
    "lambda x: x ** 2",
    "lambda t: t[0] * t[1]",
    "lambda s: s[:1000]",
    "lambda s: s.ljust(1000)",
]


def _rng(rng: random.Random) -> str:
    return rng.choice(["0", "1", "2", "10", "100", "1000", "10000", "1000000", "1000000000", "10**9"])


def _value(rng: random.Random, depth: int) -> str:
    if depth <= 0:
        return rng.choice(_STRINGS + _INTS + _SEQS)
    choice = rng.randrange(18)
    if choice == 0:
        return rng.choice(_STRINGS + _INTS + _SEQS)
    if choice == 1:
        return f"({_value(rng, depth - 1)}) * ({_rng(rng)})"
    if choice == 2:
        return f"({_value(rng, depth - 1)}) + ({_value(rng, depth - 1)})"
    if choice == 3:
        return f"({_value(rng, depth - 1)}) ** ({_rng(rng)})"
    if choice == 4:
        return f'f"{{{_value(rng, depth - 1)}}}"'
    if choice == 5:
        return f'f"{{{_value(rng, depth - 1)}}}{{{_value(rng, depth - 1)}}}"'
    if choice == 6:
        return f'f"{{{_value(rng, depth - 1)}:1000}}"'
    if choice == 7:
        return f"({_value(rng, depth - 1)}) + ''"
    if choice == 8:
        v = _value(rng, depth - 1)
        for _ in range(rng.randint(1, 3)):
            v = f"({v}).replace('a', 'a' * 1000)"
        return v
    if choice == 9:
        piece = rng.choice(["'a' * 1000", "'a' * 10000", "str(0)"])
        return f"''.join({piece} for _ in range({_rng(rng)}))"
    if choice == 10:
        return f'({_value(rng, depth - 1)}).encode("utf-32").hex()'
    if choice == 11:
        return f"({_value(rng, depth - 1)}).ljust({_rng(rng)})"
    if choice == 12:
        return f"bytes({_rng(rng)})"
    if choice == 13:
        return f"list(range({_rng(rng)}))"
    if choice == 14:
        return f"str(0) * ({_rng(rng)})"
    if choice == 15:
        return f"1 << ({_rng(rng)})"
    if choice == 16:
        return f"sorted({_value(rng, depth - 1)})"
    return f"({_value(rng, depth - 1)})[0]"


def _comp(rng: random.Random) -> str:
    kind = rng.randrange(4)
    n = rng.choice(["10", "100", "1000", "10000"])
    elem = rng.choice(["x", "'a'", "'a' * 1000", "[0] * 1000", "x * x", "str(x)"])
    if kind == 0:
        return f"[{elem} for x in range({n})]"
    if kind == 1:
        return f"{{{elem} for x in range({n})}}"
    if kind == 2:
        return f"{{x: {elem} for x in range({n})}}"
    return f"list({elem} for x in range({n}))"


def _strategy(rng: random.Random, depth: int) -> str:
    if depth <= 0:
        return rng.choice([
            "st.just(" + _value(rng, 1) + ")",
            "st.integers()",
            "st.text(max_size=" + rng.choice(["5", "100", "1000"]) + ")",
            "st.binary(max_size=" + rng.choice(["5", "100", "1000"]) + ")",
            "st.lists(st.integers(), max_size=" + rng.choice(["3", "100", "1000"]) + ")",
            "st.dates()",
            "st.sampled_from(['x', 'y'])",
        ])
    choice = rng.randrange(22)
    if choice == 0:
        return "st.just(" + _value(rng, rng.randint(1, 3)) + ")"
    if choice == 1:
        return "st.just(" + _comp(rng) + ")"
    if choice == 2:
        base = rng.choice([
            "st.text(max_size=1000)",
            "st.text()",
            "st.integers()",
            "st.integers(0, 1000)",
            "st.lists(st.integers(), max_size=1000)",
            "st.lists(st.integers(), max_size=5)",
            "st.tuples(st.integers(), st.integers())",
            "st.binary(max_size=1000)",
        ])
        for _ in range(rng.randint(1, 20)):
            base += ".map(" + rng.choice(_MAP_LAMBDAS) + ")"
        return base
    if choice == 3:
        n = rng.choice(["1", "2", "5", "100", "1000"])
        inner = rng.choice([
            "st.integers()",
            "st.text(max_size=" + n + ")",
            "st.text(min_size=" + n + ", max_size=" + n + ")",
            "st.lists(st.integers(), min_size=" + n + ", max_size=" + n + ")",
            "st.binary(min_size=" + n + ", max_size=" + n + ")",
        ])
        return f"st.lists({inner}, min_size={n}, max_size={n})"
    if choice == 4:
        n = rng.choice(["2", "5", "100", "1000"])
        inner = f"st.text(min_size={n}, max_size={n})"
        mid = f"st.lists({inner}, min_size={n}, max_size={n})"
        return f"st.lists({mid}, min_size={n}, max_size={n})"
    if choice == 5:
        n = rng.choice(["5", "100", "1000"])
        return f"st.integers(0, {n}).flatmap(lambda k: st.lists(st.integers(), min_size=k, max_size=k))"
    if choice == 6:
        return f"st.integers(0, {rng.choice(['5','100','1000'])}).flatmap(lambda k: st.binary(min_size=k, max_size=k))"
    if choice == 7:
        return f"st.recursive(st.integers(), lambda c: st.lists(c, min_size=2, max_size=2), max_leaves={rng.choice(['10','100','1000','1000000000'])})".replace("st.integers", "st.integers")
    if choice == 8:
        return f"st.recursive(st.integers(), lambda c: st.lists(c, min_size=2, max_size=2), max_leaves={rng.choice(['10','100','1000','1000000000'])})"
    if choice == 9:
        return "st.deferred(lambda: " + _strategy(rng, depth - 1) + ")"
    if choice == 10:
        return "(lambda f: f(f))(lambda f: st.deferred(lambda: f(f)))"
    if choice == 11:
        return "st.binary(min_size=" + rng.choice(["10", "1000", "1000000000"]) + ")"
    if choice == 12:
        return "st.lists(st.integers(), max_size=" + rng.choice(["1000", "1000000000"]) + ")"
    if choice == 13:
        return "st.integers(min_value=" + _value(rng, 1) + ")"
    if choice == 14:
        return "st.just(" + _value(rng, 1) + ").map(" + rng.choice(_MAP_LAMBDAS) + ")"
    if choice == 15:
        return "st.one_of(" + _strategy(rng, depth - 1) + ", " + _strategy(rng, depth - 1) + ")"
    if choice == 16:
        return "st.tuples(" + _strategy(rng, depth - 1) + ", " + _strategy(rng, depth - 1) + ")"
    if choice == 17:
        return 'st.builds(lambda a, b: f"{a}.{b}", st.integers(0, 9), st.integers(0, 9))'
    if choice == 18:
        base = "st.text(max_size=" + rng.choice(["5", "100", "1000"]) + ")"
        return base + ".filter(lambda s: " + rng.choice(["len(s) > 0", "s != 'a'", "s + s != ''", "True"]) + ")"
    if choice == 19:
        fixed = rng.choice(FIXED)
        return fixed + ".map(" + rng.choice(_MAP_LAMBDAS) + ")"
    if choice == 20:
        return "st.just(" + _value(rng, rng.randint(2, 4)) + ")"
    return "st.sets(" + rng.choice(["st.integers()", "st.text(max_size=100)", "st.binary(max_size=100)"]) + ", max_size=" + rng.choice(["10", "1000"]) + ")"


def generate_cases(n: int, seed: int) -> list[str]:
    rng = random.Random(seed)
    out: list[str] = []
    for _ in range(n):
        out.append(_strategy(rng, rng.randint(0, 3)))
    return out


def _print_report(results: list[CaseResult], fixed_count: int, legit_count: int) -> bool:
    counts = {
        "rejected_validate": 0,
        "rejected_eval": 0,
        "rejected_draw": 0,
        "ok": 0,
        "TIMEOUT": 0,
        "OVER_100MB": 0,
        "CRASH": 0,
    }
    for res in results:
        counts[res.status] = counts.get(res.status, 0) + 1
    print(
        "counts: "
        + " ".join(f"{k}={counts.get(k, 0)}" for k in (
            "rejected_validate", "rejected_eval", "rejected_draw", "ok",
            "TIMEOUT", "OVER_100MB", "CRASH"
        ))
    )
    bad = False
    for res in results:
        if res.status in ("TIMEOUT", "OVER_100MB", "CRASH"):
            print(f"{res.status}: {res.expr}")
            print(f"  detail: {res.detail}")
            bad = True
    for res in results[:fixed_count]:
        if not res.status.startswith("rejected_"):
            print(f"FIXED_BAD: {res.status}: {res.expr} ({res.detail})")
            bad = True
    for res in results[fixed_count:fixed_count + legit_count]:
        if res.status != "ok":
            print(f"LEGIT_BAD: {res.status}: {res.expr} ({res.detail})")
            bad = True
    return bad


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    random_cases = generate_cases(args.n, args.seed)
    exprs = FIXED + LEGIT + random_cases
    results = run_cases(exprs, workers=args.workers)
    bad = _print_report(results, len(FIXED), len(LEGIT))
    _, ceiling_bad = run_ceiling(workers=args.workers)
    return 1 if bad or ceiling_bad else 0


if __name__ == "__main__":
    raise SystemExit(main())

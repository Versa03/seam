"""Seeded-bad mutant sweep over the behavior-keeping fixtures (PLAN section 4.2 operators).

    python tools/mutant_sweep.py [--ground-examples 10000] [--jobs 4] [--json out/mutants.json]

1. For each fixture with `mutate = true`, apply every operator site from tools/mutants.py to new.py.
2. Ground truth: tools/oracle.py runs each mutant against old.py in its own process, with its own
   comparison, at --ground-examples inputs on each of two seeds. The oracle runs each job twice when
   the fixture carries strategy overrides: once with them and once with inputs derived from the
   annotations alone. A mutant is distinguishable when the override pass finds a differing input;
   strategy_limited when only the unrestricted pass finds one (reported with its input, never silently
   dropped, and not a violation); dropped when neither pass finds one. An oracle error or a missing
   answer is unclassified, and any unclassified mutant fails the sweep.
3. Default budget: Seam runs every mutant at max_examples=500, seed 1729. Each distinguishable mutant
   must come back DIVERGENCE. Anything else is a violation and the script exits 1. Seam's verdicts on
   strategy_limited and dropped mutants are reported, not judged.
"""
from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.fixtures import Case, load_cases, run_cases  # noqa: E402
from tools.mutants import generate  # noqa: E402

GROUND_SEEDS = (424242, 8675309)
ORACLE = ROOT / "tools" / "oracle.py"


def mutant_cases(cases: list[Case]) -> list[tuple[Case, str]]:
    out = []
    for case in cases:
        if not case.mutate:
            continue
        for m in generate(case.new_src, case.function):
            if ast.dump(ast.parse(m.source)) == ast.dump(ast.parse(case.new_src)):
                continue
            name = f"{case.name}__m_{m.operator}_{m.site}"
            out.append((replace(case, name=name, new_src=m.source, expect="DIVERGENCE", mutate=False), m.operator))
    return out


def oracle(case: Case, examples: int, timeout_s: float = 2.0) -> dict:
    job = {"old_src": case.old_src, "new_src": case.new_src, "function": case.function,
           "strategy": case.strategy, "examples": examples, "seeds": list(GROUND_SEEDS), "timeout_s": timeout_s}
    try:
        proc = subprocess.run([sys.executable, str(ORACLE)], input=json.dumps(job), capture_output=True,
                              text=True, encoding="utf-8", timeout=900)
    except subprocess.TimeoutExpired:
        return {"outcome": "error", "detail": "oracle process timed out"}
    lines = proc.stdout.strip().splitlines()
    if not lines:
        return {"outcome": "error", "detail": f"no answer, exit {proc.returncode}: {proc.stderr[-300:]}"}
    try:
        answer = json.loads(lines[-1])
    except json.JSONDecodeError:
        answer = None
    if proc.returncode != 0 or not isinstance(answer, dict) or "outcome" not in answer:
        return {"outcome": "error", "detail": f"exit {proc.returncode}, answer {lines[-1][:200]!r}"}
    return answer


def _outcome(receipt, case: Case) -> str:
    r = next((r for r in receipt.results if r.pair.id == case.id), None)
    if r is None:
        return "MISSING"
    if r.verdict is None:
        return r.pair.status.upper()
    return r.verdict.value + (f":{r.reason.value}" if r.reason else "")


def classify(answer: dict) -> str:
    if answer.get("outcome") == "difference":
        if answer.get("pass") == "fixture":
            return "distinguishable"
        if answer.get("pass") == "unrestricted":
            return "strategy_limited"
        return "unclassified"
    if answer.get("outcome") == "no_difference":
        return "dropped"
    return "unclassified"


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--ground-examples", type=int, default=10000)
    ap.add_argument("--default-examples", type=int, default=500)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--json", type=Path)
    args = ap.parse_args(argv)

    t0 = time.monotonic()
    pairs = mutant_cases(load_cases())
    cases = [c for c, _ in pairs]
    op_of = {c.name: op for c, op in pairs}
    sources = len({c.name.split("__m_")[0] for c in cases})
    print(f"{len(cases)} mutants from {sources} fixtures")
    if not cases:
        print("FAIL: no mutants generated")
        return 1

    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        truths = list(pool.map(lambda c: oracle(c, args.ground_examples), cases))
    ground = {c.name: t for c, t in zip(cases, truths)}
    classes = {c.name: classify(ground[c.name]) for c in cases}
    distinguishable = [c for c in cases if classes[c.name] == "distinguishable"]
    strategy_limited = [c for c in cases if classes[c.name] == "strategy_limited"]
    dropped = [c for c in cases if classes[c.name] == "dropped"]
    unclassified = [c for c in cases if classes[c.name] == "unclassified"]
    print(f"oracle ({args.ground_examples} inputs x {len(GROUND_SEEDS)} seeds, {time.monotonic() - t0:.0f} s): "
          f"{len(distinguishable)} distinguishable, {len(strategy_limited)} strategy_limited "
          f"(difference only without overrides), {len(dropped)} dropped (no differing input found), "
          f"{len(unclassified)} unclassified")
    for op, n in sorted(Counter(op_of[c.name] for c in dropped).items()):
        print(f"  dropped {n:>3}  {op}")
    for c in strategy_limited:
        print(f"  STRATEGY_LIMITED {c.name}: input {ground[c.name].get('input')}")
    for c in unclassified:
        print(f"  UNCLASSIFIED {c.name}: {ground[c.name].get('detail')}")

    receipt = run_cases(cases, seed=1729, max_examples=args.default_examples)
    rows, violations = [], []
    for c in cases:
        row = {"mutant": c.name, "operator": op_of[c.name], "ground": ground[c.name],
               "classification": classes[c.name], "distinguishable": c in distinguishable,
               "default": _outcome(receipt, c)}
        if c in distinguishable and row["default"] != "DIVERGENCE":
            violations.append(row)
        rows.append(row)

    per_op = Counter(op_of[c.name] for c in distinguishable)
    caught = Counter(r["operator"] for r in rows if r["distinguishable"] and r["default"] == "DIVERGENCE")
    for op in sorted(per_op):
        print(f"  {op:<22} {caught[op]}/{per_op[op]} caught at default budget")
    print(f"default budget ({args.default_examples} examples, seed 1729): "
          f"{len(distinguishable) - len(violations)}/{len(distinguishable)} distinguishable mutants reported DIVERGENCE")
    for v in violations:
        print(f"  VIOLATION {v['mutant']}: {v['default']} (oracle input {v['ground'].get('input')})")
    dropped_names = {c.name for c in dropped}
    seam_on_dropped = Counter(r["default"] for r in rows if r["mutant"] in dropped_names)
    if seam_on_dropped:
        print("seam on dropped mutants: " + ", ".join(f"{k} {n}" for k, n in sorted(seam_on_dropped.items())))
    limited_names = {c.name for c in strategy_limited}
    seam_on_limited = Counter(r["default"] for r in rows if r["mutant"] in limited_names)
    if seam_on_limited:
        print("seam on strategy_limited mutants: " + ", ".join(f"{k} {n}" for k, n in sorted(seam_on_limited.items())))
    print(f"done in {time.monotonic() - t0:.1f} s")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(rows, indent=2, default=repr), encoding="utf-8")
    if not distinguishable:
        print("FAIL: no distinguishable mutants")
    return 1 if (violations or unclassified or not distinguishable) else 0


if __name__ == "__main__":
    sys.exit(main())

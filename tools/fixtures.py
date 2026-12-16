"""Run every fixture pair through `seam check` and compare verdicts with case.toml.

    python tools/fixtures.py [--only GLOB] [--seed N] [--max-examples N] [--keep DIR]

All fixtures go into one temporary git repo as fx/<dir>.py, base commit = old.py, head commit = new.py,
so one run exercises the real pipeline: pairer, gates, worktrees, workers, receipt.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass, field as dc_field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from seam_diff.check import run_check  # noqa: E402
from seam_diff.config import parse_config  # noqa: E402
from seam_diff.model import Receipt  # noqa: E402

PAIRS = ROOT / "fixtures" / "pairs"
HARNESS_CONFIG = {"timeout_s": 1.0, "max_functions": 100000, "job_budget_s": 100000.0}


@dataclass(frozen=True)
class Case:
    name: str  # directory name, also the module name under fx/
    function: str
    expect: str
    old_src: str
    new_src: str
    reason: str | None = None
    field: str | None = None
    witness: tuple[str, ...] | None = None
    minimal_args: tuple[str, ...] | None = None
    pure: bool = False
    mutate: bool = False
    expect_resource_regression: bool | None = None
    expect_mem_regression: bool | None = None
    expect_cpu_regression: bool | None = None
    expect_scaling_regression: bool | None = None
    expect_opcode_regression: bool | None = None
    expect_new_class: str | None = None
    strategy: dict[str, str] = dc_field(default_factory=dict)
    note: str | None = None

    @property
    def id(self) -> str:
        return f"fx/{self.name}.py::{self.function}"


def load_cases(pairs: Path = PAIRS, only: str | None = None) -> list[Case]:
    cases = []
    for d in sorted(p for p in pairs.iterdir() if p.is_dir()):
        if only and not fnmatch.fnmatchcase(d.name, only):
            continue
        meta = tomllib.loads((d / "case.toml").read_text(encoding="utf-8"))
        cases.append(
            Case(
                name=d.name,
                function=meta["function"],
                expect=meta["expect"],
                old_src=(d / "old.py").read_text(encoding="utf-8"),
                new_src=(d / "new.py").read_text(encoding="utf-8"),
                reason=meta.get("reason"),
                field=meta.get("field"),
                witness=tuple(meta["witness"]) if "witness" in meta else None,
                minimal_args=tuple(meta["minimal_args"]) if "minimal_args" in meta else None,
                pure=bool(meta.get("pure", False)),
                mutate=bool(meta.get("mutate", False)),
                expect_resource_regression=meta.get("expect_resource_regression"),
                expect_mem_regression=meta.get("expect_mem_regression"),
                expect_cpu_regression=meta.get("expect_cpu_regression"),
                expect_scaling_regression=meta.get("expect_scaling_regression"),
                expect_opcode_regression=meta.get("expect_opcode_regression"),
                expect_new_class=meta.get("expect_new_class"),
                strategy=dict(meta.get("strategy", {})),
                note=meta.get("note"),
            )
        )
    return cases


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=seam", "-c", "user.email=seam@example.invalid", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    )


def build_repo(cases: list[Case], dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    _git(dest, "init", "-q", "-b", "main")
    fx = dest / "fx"
    fx.mkdir(exist_ok=True)
    (fx / "__init__.py").write_text("", encoding="utf-8")
    for case in cases:
        (fx / f"{case.name}.py").write_text(case.old_src, encoding="utf-8", newline="\n")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "-m", "base")
    for case in cases:
        (fx / f"{case.name}.py").write_text(case.new_src, encoding="utf-8", newline="\n")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "--allow-empty", "-m", "head")


def harness_config(cases: list[Case], **overrides):
    data = dict(HARNESS_CONFIG)
    data["pure"] = [c.id for c in cases if c.pure]
    data["strategies"] = {c.id: c.strategy for c in cases if c.strategy}
    data.update(overrides)
    return parse_config(data)


def run_cases(cases: list[Case], *, seed: int = 1729, keep: Path | None = None, quiet: bool = True,
              **config_overrides) -> Receipt:
    tmp = Path(tempfile.mkdtemp(prefix="seam-fx-"))
    repo = keep or tmp / "repo"
    try:
        build_repo(cases, repo)
        cfg = harness_config(cases, **config_overrides)
        say = None if quiet else (lambda m: print(m, file=sys.stderr, flush=True))
        return run_check(repo, "HEAD~1", "HEAD", seed=seed, cfg=cfg, progress=say)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def judge(case: Case, receipt: Receipt) -> str | None:
    """None when the result matches the case, else a one-line mismatch description."""
    result = next((r for r in receipt.results if r.pair.id == case.id), None)
    if result is None:
        return "no result"
    got = result.verdict.value if result.verdict else result.pair.status.upper()
    if got != case.expect:
        extra = f" ({result.reason.value}: {result.detail})" if result.reason else ""
        return f"expected {case.expect}, got {got}{extra}"
    if case.reason and (result.reason is None or result.reason.value != case.reason):
        return f"expected reason {case.reason}, got {result.reason.value if result.reason else None} ({result.detail})"
    if case.expect == "DIVERGENCE":
        div = result.divergence
        if div is None:
            return "DIVERGENCE without a counterexample"
        if case.field and div.field != case.field:
            return f"expected field {case.field}, got {div.field}"
        if case.minimal_args is not None and tuple(div.args_repr) != case.minimal_args:
            return f"expected minimal args {case.minimal_args}, got {div.args_repr}"
    expectations = (
        ("resource", case.expect_resource_regression),
        ("mem", case.expect_mem_regression),
        ("cpu", case.expect_cpu_regression),
        ("scaling", case.expect_scaling_regression),
        ("opcode", case.expect_opcode_regression),
    )
    if any(expected is not None for _, expected in expectations):
        resources = result.resources
        if resources is None:
            return "expected resource profile, got None"
        actual = {
            "resource": resources.has_regression,
            "mem": resources.mem_regression,
            "cpu": resources.cpu_regression,
            "scaling": bool(resources.scaling and resources.scaling.scaling_regression),
            "opcode": resources.opcode_regression,
        }
        for label, expected in expectations:
            if expected is not None and actual[label] != expected:
                return f"expected {label} regression {expected}, got {actual[label]}"
    if case.expect_new_class is not None:
        resources = result.resources
        if resources is None:
            return "expected resource profile, got None"
        if resources.scaling is None:
            return f"expected new class {case.expect_new_class}, got None"
        if resources.scaling.new_class != case.expect_new_class:
            return (
                f"expected new class {case.expect_new_class}, "
                f"got {resources.scaling.new_class}"
            )
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--seed", type=int, default=1729)
    ap.add_argument("--max-examples", type=int, default=500)
    ap.add_argument("--keep", type=Path)
    ap.add_argument("--json", type=Path, help="write per-case outcomes as JSON")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    cases = load_cases(only=args.only)
    t0 = time.monotonic()
    receipt = run_cases(cases, seed=args.seed, keep=args.keep, quiet=not args.verbose,
                        max_examples=args.max_examples)
    rows, failures = [], 0
    for case in cases:
        problem = judge(case, receipt)
        failures += problem is not None
        result = next((r for r in receipt.results if r.pair.id == case.id), None)
        shown = ""
        if result is not None and result.divergence is not None:
            shown = ", ".join(result.divergence.args_repr)
        rows.append({"case": case.name, "expect": case.expect, "ok": problem is None, "problem": problem,
                     "counterexample": shown})
        mark = "ok  " if problem is None else "FAIL"
        print(f"{mark} {case.name:<44} {case.expect:<20} {problem or shown}"[:160])
    print(f"{len(cases) - failures}/{len(cases)} fixtures match in {time.monotonic() - t0:.1f} s")
    if args.json:
        args.json.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

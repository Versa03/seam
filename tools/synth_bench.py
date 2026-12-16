"""Benchmark harness for model-written strategy synthesis (CONTRACTS section 11).

    python -m tools.synth_bench [--functions DIR] [--limit N] [--out PATH] [--rounds N]

Builds one throwaway git repo: commit A holds every functions-dir *.py file as
bm/<name>.py, commit B holds the same files with a behavior-identical `_ = None`
inserted at the top of each function body so the pairer reports every function
modified. Each pair is then synthesized from scratch (fresh cache dir per
function) and measured.
"""
from __future__ import annotations

import argparse
import ast
import json
import math
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import seam_diff.probe  # noqa: E402
import seam_diff.synth  # noqa: E402
from seam_diff.config import fast_model  # noqa: E402
from seam_diff.llm import client_from_env  # noqa: E402
from seam_diff.model import Config  # noqa: E402
from seam_diff.pairer import pair_functions  # noqa: E402
from seam_diff.pool import WorkerPool  # noqa: E402
from seam_diff.strategy import NoStrategy, StrategyPlan  # noqa: E402
from seam_diff.worktree import git as wt_git  # noqa: E402
from seam_diff.worktree import worktrees  # noqa: E402

SCHEMA = "synth-bench/v1"
DEFAULT_FUNCTIONS = ROOT / "bench" / "synth" / "functions"
DEFAULT_OUT = ROOT / "bench" / "synth" / "results.json"
EXIT_CHECK_LINE = "EXIT CHECK: validity >= 80% and p50 < 8 s"


class BenchError(RuntimeError):
    pass


# --- repo construction -------------------------------------------------------

def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=seam", "-c", "user.email=seam@example.invalid",
         "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise BenchError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def _is_docstring(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and isinstance(stmt.value.value, str)
    )


def mutated_source(text: str) -> str | None:
    """Same module with `_ = None` inserted after the docstring (or at the top of
    the body) of every function. Returns None when the file has no function."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            noop = ast.Assign(
                targets=[ast.Name(id="_", ctx=ast.Store())],
                value=ast.Constant(value=None),
            )
            node.body.insert(1 if _is_docstring(node.body[0]) else 0, noop)
            count += 1
    if not count:
        return None
    ast.fix_missing_locations(tree)
    return ast.unparse(tree) + "\n"


def _load_functions(functions_dir: Path, limit: int | None) -> list[tuple[str, bytes]]:
    functions_dir = Path(functions_dir)
    if not functions_dir.is_dir():
        raise BenchError(f"functions dir not found: {functions_dir}")
    files = sorted(
        p for p in functions_dir.iterdir()
        if p.is_file() and p.name.endswith(".py") and not p.name.startswith("_")
    )
    if limit is not None:
        files = files[:limit]
    if not files:
        raise BenchError(f"no *.py files in {functions_dir}")
    return [(p.name, p.read_bytes()) for p in files]


def build_bench_repo(functions: list[tuple[str, bytes]], dest: Path) -> tuple[str, str]:
    """Commit A = original files, commit B = same files with the no-op insert."""
    dest.mkdir(parents=True, exist_ok=True)
    _git(dest, "init", "-q", "-b", "main")
    bm = dest / "bm"
    bm.mkdir()
    for name, raw in functions:
        (bm / name).write_bytes(raw)
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "-m", "base")
    for name, raw in functions:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        mutated = mutated_source(text)
        if mutated is not None:
            (bm / name).write_text(mutated, encoding="utf-8", newline="\n")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "--allow-empty", "-m", "head")
    sha_a = _git(dest, "rev-parse", "HEAD~1").strip()
    sha_b = _git(dest, "rev-parse", "HEAD").strip()
    return sha_a, sha_b


# --- synthesis records --------------------------------------------------------

def _seed_for_key(key: str) -> int:
    fn = getattr(seam_diff.synth, "seed_for", None)
    if callable(fn):
        try:
            return int(fn(key))
        except Exception:
            pass
    return int(key[:8], 16)


def _rounds_used(rounds: tuple[Any, ...], info: Any | None = None) -> int:
    # Repair rounds used = model calls - 1. A cache hit makes no calls, so the
    # cached Strategy.info.rounds is the only source.
    if rounds:
        return max(len(rounds) - 1, 0)
    if info is not None and info.rounds is not None:
        return int(info.rounds)
    return 0


def _coverage_key(probe: Any) -> float:
    return probe.branch_pct if probe.branch_pct is not None else 100.0


def chosen_probe(rounds: Iterable[Any], rejection_rate: float | None) -> Any | None:
    """The probe of the round CONTRACTS 11.4 chose: the error-free probed round
    whose rejection rate equals the chosen one, highest coverage (None counts
    as 100%). Probes that errored are never candidates."""
    if rejection_rate is None:
        return None
    probes = [
        r.probe for r in rounds
        if r.probe is not None and r.probe.error is None
        and r.probe.rejection_rate == rejection_rate
    ]
    if not probes:
        return None
    return max(probes, key=_coverage_key)


def _invalid_reason(rate: float | None, rounds: tuple[Any, ...]) -> str:
    if rate is not None:
        return f"rejection_rate {rate:.3f} is not < 0.5"
    for record in reversed(rounds):
        if record.error:
            return str(record.error)
        if record.probe is not None and record.probe.error:
            return str(record.probe.error)
    return "no probe result"


class _RecordingClient:
    """Client proxy that records Reply.model and latency of every chat() call."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.model = getattr(inner, "model", "")
        self.models: list[str] = []
        self.latencies_s: list[float] = []

    def chat(self, messages: Any, **kwargs: Any) -> Any:
        reply = self._inner.chat(messages, **kwargs)
        self.models.append(reply.model)
        self.latencies_s.append(float(reply.latency_s))
        return reply


def _outcome_record(outcome: Any, recording: _RecordingClient) -> dict[str, Any]:
    result = outcome.result
    rounds = tuple(outcome.rounds or ())
    rec: dict[str, Any] = {
        "valid": False,
        "rejection_rate": None,
        "branch_pct": None,
        "rounds": 0,
        "model_calls": len(recording.models) or len(rounds),
        "latencies_s": (
            list(recording.latencies_s) if recording.latencies_s
            else [float(r.latency_s) for r in rounds]
        ),
        "models": list(recording.models),
        "expr": None,
        "cache_hit": bool(outcome.cache_hit),
        "elapsed_s": float(outcome.elapsed_s),
        "error": None,
    }
    if isinstance(result, NoStrategy):
        rec["error"] = result.detail or "no strategy"
        rec["rounds"] = _rounds_used(rounds)
    elif isinstance(result, StrategyPlan):
        info = result.info
        rec["expr"] = info.expr
        if not rec["models"]:
            rec["models"] = [info.model] if info.model else []
        rec["rounds"] = _rounds_used(rounds, info)
        rate = info.rejection_rate
        rec["rejection_rate"] = rate
        probe = chosen_probe(rounds, rate)
        rec["branch_pct"] = probe.branch_pct if probe is not None else None
        rec["valid"] = rate is not None and rate < 0.5
        if not rec["valid"]:
            rec["error"] = _invalid_reason(rate, rounds)
    else:
        rec["error"] = f"unexpected synthesize result: {type(result).__name__}"
        rec["rounds"] = _rounds_used(rounds)
    return rec


def _run_one(
    repo: Path,
    base_sha: str,
    pair: Any,
    pool: WorkerPool,
    client: Any,
    cfg: Config,
    cache_dir: Path,
    say: Callable[[str], None],
) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "name": pair.qualname,
        "id": pair.id,
        "path": pair.path,
        "valid": False,
        "rejection_rate": None,
        "branch_pct": None,
        "rounds": 0,
        "model_calls": 0,
        "latencies_s": [],
        "models": [],
        "expr": None,
        "cache_hit": False,
        "elapsed_s": 0.0,
        "error": None,
    }
    t0 = time.monotonic()
    recording = _RecordingClient(client)
    try:
        ctx = seam_diff.synth.gather_context(repo, base_sha, pair)
        key = seam_diff.synth.cache_key(ctx)
        seed = _seed_for_key(key)
        cache_dir.mkdir(parents=True, exist_ok=True)

        def probe_fn(plan: Any, _pair: Any = pair, _seed: int = seed) -> Any:
            return seam_diff.probe.probe(_pair, plan, pool.old, cfg, _seed)

        outcome = seam_diff.synth.synthesize(
            pair, ctx, {}, client=recording, probe_fn=probe_fn,
            cache_dir=cache_dir, cfg=cfg,
        )
    except Exception as exc:
        rec["error"] = f"{type(exc).__name__}: {exc}"
        rec["elapsed_s"] = time.monotonic() - t0
        say(f"  fail {pair.id}: {rec['error'][:120]}")
        return rec
    rec.update(_outcome_record(outcome, recording))
    mark = "ok  " if rec["valid"] else "bad "
    say(
        f"  {mark} {pair.id} rounds={rec['rounds']} calls={rec['model_calls']} "
        f"{rec['elapsed_s']:.1f}s"
    )
    return rec


# --- statistics ---------------------------------------------------------------

def percentile(values: Iterable[float], pct: float) -> float | None:
    """Nearest-rank percentile: sort, take element at rank ceil(pct/100 * n)."""
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return None
    rank = max(1, math.ceil(pct * len(vals) / 100.0 - 1e-9))
    return vals[min(rank, len(vals)) - 1]


def exit_check(valid_rate: float, p50_elapsed_s: float | None) -> str:
    ok = valid_rate >= 0.8 and p50_elapsed_s is not None and p50_elapsed_s < 8.0
    return "PASS" if ok else "FAIL"


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(records)
    valid = sum(1 for r in records if r.get("valid"))
    times = [r.get("elapsed_s") for r in records]
    calls = [lat for r in records for lat in r.get("latencies_s", ())]
    hist: dict[str, int] = {"0": 0, "1": 0, "2": 0, "3": 0, "failed": 0}
    for r in records:
        key = str(r.get("rounds", 0)) if r.get("valid") else "failed"
        hist[key] = hist.get(key, 0) + 1
    models = sorted({m for r in records for m in r.get("models", ())})
    valid_rate = valid / n if n else 0.0
    p50 = percentile(times, 50)
    return {
        "functions": n,
        "valid": valid,
        "valid_rate": valid_rate,
        "p50_elapsed_s": p50,
        "p95_elapsed_s": percentile(times, 95),
        "p50_call_latency_s": percentile(calls, 50),
        "rounds_histogram": hist,
        "models": models,
        "exit_check": exit_check(valid_rate, p50),
    }


def _fmt(value: float | None) -> str:
    return f"{value:.2f}" if value is not None else "n/a"


def format_report(payload: dict[str, Any]) -> str:
    s = payload["summary"]
    hist = ", ".join(f"{k}={v}" for k, v in s["rounds_histogram"].items())
    return "\n".join(
        [
            f"synth bench: {s['functions']} functions, {s['valid']} valid "
            f"({s['valid_rate'] * 100:.1f}%)",
            f"wall time p50 {_fmt(s['p50_elapsed_s'])} s, "
            f"p95 {_fmt(s['p95_elapsed_s'])} s",
            f"call latency p50 {_fmt(s['p50_call_latency_s'])} s",
            "percentiles: nearest-rank on sorted values",
            f"rounds histogram: {hist}",
            f"models seen: {', '.join(s['models']) or 'none'}",
            f"{EXIT_CHECK_LINE}: {s['exit_check']}",
        ]
    )


def _repo_head() -> str:
    try:
        return wt_git(ROOT, "rev-parse", "HEAD").strip()
    except Exception:
        return "unknown"


# --- driver -------------------------------------------------------------------

def run_bench(
    functions_dir: Path,
    *,
    limit: int | None = None,
    out: Path = DEFAULT_OUT,
    rounds: int | None = None,
    client: Any | None = None,
    cfg: Config | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run the whole benchmark; returns the payload also written to `out`."""
    cfg = cfg or Config()
    if rounds is not None:
        cfg = replace(cfg, synth_rounds=rounds)
    if client is None:
        client = client_from_env(fast_model(cfg))
        if client is None:
            raise BenchError("set FIREWORKS_API_KEY")
    functions = _load_functions(Path(functions_dir), limit)
    say = progress if progress is not None else (
        lambda m: print(m, file=sys.stderr, flush=True)
    )
    tmp = Path(tempfile.mkdtemp(prefix="seam-synth-bench-"))
    try:
        repo = tmp / "repo"
        sha_a, sha_b = build_bench_repo(functions, repo)
        pairs = [
            p for p in pair_functions(repo, sha_a, sha_b) if p.status == "modified"
        ]
        say(f"{len(pairs)} modified functions from {len(functions)} files")
        records: list[dict[str, Any]] = []
        with worktrees(repo, sha_a, sha_b) as (base_root, head_root):
            with WorkerPool(base_root, head_root) as pool:
                for i, pair in enumerate(pairs):
                    say(f"[{i + 1}/{len(pairs)}] {pair.id}")
                    records.append(
                        _run_one(
                            repo, sha_a, pair, pool, client, cfg,
                            tmp / "cache" / f"{i:03d}", say,
                        )
                    )
        payload = {
            "schema": SCHEMA,
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "repo_head_sha": _repo_head(),
            "model_requested": fast_model(cfg),
            "functions_dir": str(functions_dir),
            "bench_base_sha": sha_a,
            "bench_head_sha": sha_b,
            "summary": summarize(records),
            "records": records,
        }
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(payload, indent=2, ensure_ascii=True) + "\n",
            encoding="utf-8",
        )
        return payload
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(
        prog="synth_bench",
        description="Benchmark model-written strategy synthesis on synthetic functions.",
    )
    ap.add_argument("--functions", type=Path, default=DEFAULT_FUNCTIONS,
                    help="directory of *.py files, one function each")
    ap.add_argument("--limit", type=int, default=None, help="max functions to run")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT,
                    help="JSON results path")
    ap.add_argument("--rounds", type=int, default=None,
                    help="override cfg.synth_rounds (repair rounds)")
    args = ap.parse_args(argv)
    cfg = Config()
    if args.rounds is not None:
        cfg = replace(cfg, synth_rounds=args.rounds)
    client = client_from_env(fast_model(cfg))
    if client is None:
        print("set FIREWORKS_API_KEY", file=sys.stderr)
        return 2
    try:
        payload = run_bench(
            args.functions, limit=args.limit, out=args.out, client=client, cfg=cfg
        )
    except BenchError as exc:
        print(f"synth_bench: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 2
    print(format_report(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main())

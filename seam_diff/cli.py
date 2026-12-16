"""Command line: `seam check`, `seam repro`, `seam publish`, `seam should-run`. Exit codes per PRD FR15, FR16, and FR20."""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from seam_diff.model import REASON_TEXT, Reason, Verdict

EXIT_CLEAN = 0
EXIT_DIVERGENCE = 1
EXIT_TOOL_ERROR = 2

_LABEL = {
    Verdict.DIVERGENCE: "DIVERGENCE",
    Verdict.NO_DIVERGENCE_FOUND: "NO DIVERGENCE FOUND",
    Verdict.UNVERIFIABLE: "UNVERIFIABLE",
}


def _cut(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def _table(receipt) -> str:
    lines = []
    for r in receipt.results:
        label = _LABEL[r.verdict] if r.verdict else r.pair.status.upper()
        if r.reason:
            label += f" ({r.reason.value})"
        cov = ""
        if r.coverage and r.coverage.old_branch_pct is not None:
            cov = f"{r.coverage.old_branch_pct:.0f}%→{r.coverage.new_branch_pct or 0:.0f}%"
        inputs = str(r.inputs_run) if r.verdict and r.verdict != Verdict.UNVERIFIABLE else ""
        lines.append(f"{_cut(r.pair.id, 46):<46} {_cut(label, 34):<34} {inputs:>6} {cov:>11}")
        resources = r.resources
        if resources is not None and resources.has_regression:
            parts = []
            if resources.mem_regression:
                parts.append(
                    f"peak memory {resources.mem_ratio:.1f}x"
                    if resources.mem_ratio is not None
                    else "peak memory flagged"
                )
            if resources.cpu_regression:
                parts.append(
                    f"median CPU {resources.cpu_ratio:.1f}x"
                    if resources.cpu_ratio is not None
                    else "median CPU flagged"
                )
            if resources.opcode_regression:
                parts.append(
                    f"opcodes {resources.opcode_ratio:.1f}x"
                    if resources.opcode_ratio is not None
                    else "opcodes flagged"
                )
            scaling = resources.scaling
            if scaling is not None and scaling.scaling_regression:
                old_growth = scaling.old_cpu_growth
                new_growth = scaling.new_cpu_growth
                if old_growth is not None and new_growth is not None:
                    parts.append(
                        f"scaling {scaling.param} CPU growth {old_growth:.1f}x→{new_growth:.1f}x"
                    )
                else:
                    parts.append(f"scaling {scaling.param} growth flagged")
                if scaling.old_class is not None and scaling.new_class is not None:
                    parts.append(f"scaling {scaling.param} class {scaling.old_class}→{scaling.new_class}")
            prefix = "    ⚠️ resource advisory: "
            breadth = max(0, 100 - len(prefix))
            lines.append(prefix + _cut("; ".join(parts) or "flagged", breadth))
        d = r.divergence
        if d is not None:
            call = ", ".join([*d.args_repr, *(f"{k}={v}" for k, v in d.kwargs_repr.items())])
            lines.append(f"    input: {_cut(r.pair.qualname + '(' + call + ')', 88)}")
            mut = d.field == "mutation"
            lines.append(f"    old:   {_cut(_describe(d.old, mut), 88)}")
            lines.append(f"    new:   {_cut(_describe(d.new, mut), 88)}")
            lines.append(f"    differs in {d.field}{'' if d.shrunk else ' (unshrunk)'}")
            lines.append(f"    repro: {_cut(r.repro or '', 88)}")
    t = receipt.totals
    lines.append(
        f"{t['divergence']} divergence · {t['no_divergence_found']} no divergence found · "
        f"{t['unverifiable']} unverifiable · {t['skipped']} skipped · {receipt.elapsed_s:.1f} s"
    )
    return "\n".join(lines)


def _describe(obs, show_args: bool = False) -> str:
    if obs.kind == "return":
        text = f"returns {obs.value_repr}"
    elif obs.kind == "raise":
        text = f"raises {obs.exc_type}"
    elif obs.kind == "io":
        text = f"did IO ({obs.io_event})"
    else:
        kind = obs.kind if isinstance(obs.kind, str) else str(obs.kind)
        text = {"timeout": "timed out", "crash": "crashed"}.get(kind, kind)
    if show_args and obs.mutated_repr:
        text += f"; args after call {obs.mutated_repr}"
    return text


def _cmd_check(args: argparse.Namespace) -> int:
    from seam_diff.check import run_check
    from seam_diff.config import load_config
    from seam_diff.receipt import to_json, to_markdown

    repo = Path(args.repo).resolve()
    cfg = load_config(repo)
    if args.max_examples is not None:
        cfg = replace(cfg, max_examples=args.max_examples)
    progress = None if args.quiet else (lambda m: print(m, file=sys.stderr, flush=True))
    receipt = run_check(repo, args.base, args.head, seed=args.seed, cfg=cfg, fn_pattern=args.fn, progress=progress)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "receipt.json").write_text(to_json(receipt), encoding="utf-8", newline="\n")
    (out / "receipt.md").write_text(to_markdown(receipt), encoding="utf-8", newline="\n")
    if args.json:
        sys.stdout.write(to_json(receipt))
    else:
        print(_table(receipt))
    if receipt.totals["divergence"]:
        return EXIT_DIVERGENCE
    if cfg.fail_on_resource_regression and any(
        r.resources is not None and r.resources.has_regression for r in receipt.results
    ):
        return EXIT_DIVERGENCE
    return EXIT_CLEAN


def _obs_ns(obs: Any) -> Any:
    obs = obs if isinstance(obs, dict) else {}
    return SimpleNamespace(
        kind=obs.get("kind"),
        value_repr=obs.get("value_repr"),
        exc_type=obs.get("exc_type"),
        exc_msg=obs.get("exc_msg"),
        mutated_repr=obs.get("mutated_repr"),
        io_event=obs.get("io_event"),
    )


def _div_call_text(div: dict) -> str:
    args = div.get("args_repr")
    args = args if isinstance(args, (list, tuple)) else []
    kwargs = div.get("kwargs_repr")
    kwargs = kwargs if isinstance(kwargs, dict) else {}
    parts = [str(a) for a in args]
    parts.extend(f"{k}={v}" for k, v in kwargs.items())
    return ", ".join(parts)


def _cmd_repro(args: argparse.Namespace) -> int:
    from seam_diff.codec import CodecError, decode
    from seam_diff.compare import compare
    from seam_diff.model import module_name
    from seam_diff.pool import WorkerPool
    from seam_diff.receipt import from_json
    from seam_diff.worktree import worktrees

    receipt_path = Path(args.receipt)
    try:
        text = receipt_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"cannot read receipt {receipt_path}: {exc}", file=sys.stderr)
        return EXIT_TOOL_ERROR
    try:
        data = from_json(text)
    except ValueError as exc:
        print(f"invalid receipt {receipt_path}: {exc}", file=sys.stderr)
        return EXIT_TOOL_ERROR
    results = data.get("results")
    entry = (
        next((r for r in results if isinstance(r, dict) and r.get("id") == args.fn), None)
        if isinstance(results, list)
        else None
    )
    if entry is None:
        print(f"no result for {args.fn} in {args.receipt}", file=sys.stderr)
        return EXIT_TOOL_ERROR
    verdict = entry.get("verdict")
    div = entry.get("divergence")
    if verdict != "DIVERGENCE" or not isinstance(div, dict):
        status = verdict or entry.get("status") or "unknown"
        print(f"{args.fn} did not diverge (verdict: {status})", file=sys.stderr)
        return EXIT_TOOL_ERROR
    qualname = entry.get("qualname") or args.fn
    call = _div_call_text(div)
    field = div.get("field")
    if div.get("args_encoded") is None:
        print(f"input: {qualname}({call})")
        print(f"old:   {_describe(_obs_ns(div.get('old')), field == 'mutation')}")
        print(f"new:   {_describe(_obs_ns(div.get('new')), field == 'mutation')}")
        print(
            f"{args.fn} cannot be replayed automatically: the counterexample contains "
            "non-replayable argument types (such as custom objects or non-allowlisted "
            "types) that are not encodable in receipt.json",
            file=sys.stderr,
        )
        return EXIT_TOOL_ERROR
    try:
        decoded = decode(div["args_encoded"])
        if not isinstance(decoded, (tuple, list)) or len(decoded) != 2:
            raise TypeError("encoded counterexample must be a (args, kwargs) pair")
        raw_args, raw_kwargs = decoded
        if not isinstance(raw_args, (tuple, list)) or not isinstance(raw_kwargs, dict):
            raise TypeError("encoded counterexample args must be a sequence and kwargs a mapping")
        call_args = tuple(raw_args)
        call_kwargs = dict(raw_kwargs)
    except (CodecError, IndexError, KeyError, TypeError, ValueError) as exc:
        print(f"cannot decode stored counterexample for {args.fn}: {exc}", file=sys.stderr)
        return EXIT_TOOL_ERROR
    path = entry.get("path")
    base_sha = data.get("base_sha")
    head_sha = data.get("head_sha")
    seed = data.get("seed")
    if not isinstance(path, str) or not isinstance(base_sha, str) or not isinstance(head_sha, str) or not isinstance(seed, int) or isinstance(seed, bool):
        print(f"invalid receipt {receipt_path}: missing required replay fields", file=sys.stderr)
        return EXIT_TOOL_ERROR
    old_path = entry.get("old_path") or path
    raw_cfg = data.get("config")
    cfg = raw_cfg if isinstance(raw_cfg, dict) else {}
    repo = Path(args.repo).resolve()
    with worktrees(repo, base_sha, head_sha) as (base_root, head_root):
        with WorkerPool(base_root, head_root) as pool:
            for handle, mod in ((pool.old, module_name(old_path)), (pool.new, module_name(path))):
                loaded = handle.load(mod, qualname)
                if not loaded.ok:
                    print(f"load failed: {loaded.error}: {loaded.detail}", file=sys.stderr)
                    return EXIT_TOOL_ERROR
            timeout = float(cfg.get("timeout_s", 2.0))
            old = pool.old.call(module_name(old_path), qualname, call_args, call_kwargs, seed, timeout)
            new = pool.new.call(module_name(path), qualname, call_args, call_kwargs, seed, timeout)
    if "io" in (old.kind, new.kind):
        print(f"input: {qualname}({call})\nreplay did IO ({old.io_event or new.io_event}); not comparable", file=sys.stderr)
        return EXIT_TOOL_ERROR
    if old.kind == new.kind and old.kind in ("timeout", "crash"):
        print(f"input: {qualname}({call})\nboth sides {old.kind}; inconclusive", file=sys.stderr)
        return EXIT_TOOL_ERROR
    field = compare(old, new, float_tol=cfg.get("float_tol"), compare_messages=bool(cfg.get("compare_messages")))
    print(f"input: {qualname}({call})")
    print(f"old:   {_describe(old, field == 'mutation')}")
    print(f"new:   {_describe(new, field == 'mutation')}")
    if field is None:
        print("divergence did not reproduce")
        return EXIT_CLEAN
    print(f"divergence reproduces: {field} differs")
    return EXIT_DIVERGENCE


def _cmd_publish(args: argparse.Namespace) -> int:
    import dataclasses

    from seam_diff.publish import PublishError, publish_receipt

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None
    try:
        result = publish_receipt(
            Path(args.receipt),
            repo=args.repo,
            pr_number=args.pr,
            token=token,
            expected_head_sha=args.expected_head_sha,
            artifact_url=args.artifact_url,
            fail_on_divergence=args.fail_on_divergence,
            fail_on_resource_regression=args.fail_on_resource_regression,
            create_check=not args.no_check_run,
            dry_run=args.dry_run,
            api_url=args.api_url,
        )
    except (PublishError, OSError, ValueError) as exc:
        print(f"seam publish: error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_TOOL_ERROR
    sys.stdout.write(json.dumps(dataclasses.asdict(result), sort_keys=True) + "\n")
    return EXIT_CLEAN


def _cmd_should_run(args: argparse.Namespace) -> int:
    from seam_diff.config import load_config
    from seam_diff.publish import PublishError, parse_labels_json, should_trigger

    try:
        labels = parse_labels_json(args.labels_json)
        always = False
        if args.repo is not None:
            always = load_config(Path(args.repo)).always is True
        triggered, reason = should_trigger(title=args.title, labels=labels, always=always)
    except (PublishError, ValueError, OSError) as exc:
        print(f"seam should-run: error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_TOOL_ERROR
    if args.github_output is not None:
        try:
            with open(args.github_output, "a", encoding="utf-8") as handle:
                handle.write(f"should_run={'true' if triggered else 'false'}\n")
        except OSError as exc:
            print(f"seam should-run: error: cannot write output: {type(exc).__name__}", file=sys.stderr)
            return EXIT_TOOL_ERROR
    print("true" if triggered else "false")
    print(reason, file=sys.stderr)
    if args.github_output is not None:
        return EXIT_CLEAN
    return EXIT_CLEAN if triggered else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="seam", description="Differential fuzzing receipts for refactors.")
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="compare changed functions between two refs")
    check.add_argument("--repo", default=".")
    check.add_argument("--base", default="HEAD~1")
    check.add_argument("--head", default="HEAD")
    check.add_argument("--seed", type=int, default=1729)
    check.add_argument("--fn", default=None, help="glob or substring of function ids to check")
    check.add_argument("--json", action="store_true", help="print receipt.json to stdout")
    check.add_argument("--out", default=".", help="directory for receipt.json and receipt.md")
    check.add_argument("--max-examples", type=int, default=None)
    check.add_argument("--quiet", action="store_true")
    check.set_defaults(func=_cmd_check)

    repro = sub.add_parser("repro", help="replay a stored counterexample")
    repro.add_argument("--receipt", required=True)
    repro.add_argument("--fn", required=True)
    repro.add_argument("--repo", default=".")
    repro.set_defaults(func=_cmd_repro)

    publish = sub.add_parser("publish", help="publish a receipt to a pull request")
    publish.add_argument("--receipt", required=True)
    publish.add_argument("--repo", required=True, help="OWNER/NAME of the GitHub repository")
    publish.add_argument("--pr", required=True, type=int, help="pull request number")
    publish.add_argument(
        "--expected-head-sha",
        "--head-sha",
        dest="expected_head_sha",
        default=None,
        metavar="SHA",
        help="require this head SHA in the receipt before publishing",
    )
    publish.add_argument("--artifact-url", default=None, help="https URL of the receipt artifact")
    publish.add_argument("--fail-on-divergence", action="store_true")
    publish.add_argument("--fail-on-resource-regression", action="store_true")
    publish.add_argument("--no-check-run", action="store_true", help="only upsert the sticky comment")
    publish.add_argument("--dry-run", action="store_true", help="render and validate without any API calls")
    publish.add_argument("--api-url", default="https://api.github.com")
    publish.set_defaults(func=_cmd_publish)

    should_run = sub.add_parser("should-run", help="decide whether a pull request should run Seam")
    should_run.add_argument("--title", required=True)
    should_run.add_argument("--labels-json", required=True)
    should_run.add_argument("--repo", default=None, help="repository path holding seam.toml")
    should_run.add_argument("--github-output", default=None, help="file to append should_run=true/false to")
    should_run.set_defaults(func=_cmd_should_run)
    return parser


def needs_hash_seed_reexec(environ) -> bool:
    return environ.get("PYTHONHASHSEED") != "0"


def _forward_sigterm(proc: subprocess.Popen) -> Callable[[int, Any], None]:
    def handler(signum: int, frame) -> None:
        try:
            proc.terminate()
        except OSError:
            pass

    return handler


def _run_reexec_child(args: list[str]) -> int:
    env = {
        **os.environ,
        "PYTHONHASHSEED": "0",
        "SEAM_REEXEC_PARENT_PID": str(os.getpid()),
    }
    cmd = [sys.executable, "-m", "seam_diff.cli", *args]
    if os.name == "nt":
        try:
            return subprocess.run(cmd, env=env).returncode
        except KeyboardInterrupt:
            return EXIT_TOOL_ERROR
    proc = subprocess.Popen(cmd, env=env)
    forward = threading.current_thread() is threading.main_thread()
    previous = signal.signal(signal.SIGTERM, _forward_sigterm(proc)) if forward else None
    try:
        code = proc.wait()
    except KeyboardInterrupt:
        proc.kill()
        proc.wait()
        return EXIT_TOOL_ERROR
    finally:
        if forward:
            signal.signal(signal.SIGTERM, previous)
    return code if code >= 0 else 128 + (-code)


def _arm_parent_watchdog() -> None:
    raw = os.environ.pop("SEAM_REEXEC_PARENT_PID", None)
    if not raw:
        return
    try:
        parent_pid = int(raw)
    except ValueError:
        return
    from seam_diff.worker import _start_watchdog

    _start_watchdog(parent_pid)


def main(argv: list[str] | None = None, _reexec: bool = True) -> int:
    if _reexec and needs_hash_seed_reexec(os.environ):
        args = sys.argv[1:] if argv is None else argv
        return _run_reexec_child(args)
    _arm_parent_watchdog()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return EXIT_TOOL_ERROR
    except Exception as exc:
        print(f"seam: error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_TOOL_ERROR


if __name__ == "__main__":
    sys.exit(main())

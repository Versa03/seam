"""Orchestrate eval corpus stages and print status (CONTRACTS 12)."""
from __future__ import annotations

import argparse
import datetime as dt
import importlib
import json
import sys
import traceback
from collections import Counter
from pathlib import Path
from typing import Callable

from eval import store

STAGES = ["clone", "sample", "refactor", "mutate", "baseline"]
BASELINE_STATUSES = ["pass", "caught", "base_fail", "apply_failed", "error"]


class _Logger:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("a", encoding="utf-8", newline="\n")

    def __call__(self, message: object = "") -> None:
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        text = str(message)
        lines = text.splitlines() or [""]
        for line in lines:
            out = f"[{stamp}] {line}"
            print(out, flush=True)
            self._file.write(out + "\n")
            self._file.flush()

    def close(self) -> None:
        self._file.close()


def _parse_stages(value: str | None) -> list[str]:
    if not value:
        return list(STAGES)
    requested = [part.strip() for part in value.split(",") if part.strip()]
    unknown = [s for s in requested if s not in STAGES]
    if unknown:
        raise SystemExit(f"unknown stage(s): {', '.join(unknown)} (valid: {', '.join(STAGES)})")
    return requested


def run_all(*, stages: list[str], force: bool, limit: int | None) -> dict:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log_path = store.LOGS / f"run-{stamp}.log"
    log = _Logger(log_path)
    stage_results: dict[str, object] = {}
    try:
        log(f"run_corpus: stages={','.join(stages)} force={force} limit={limit}")
        for stage in stages:
            log(f"=== stage {stage} ===")
            module_name = f"eval.{stage}"
            try:
                mod = importlib.import_module(module_name)
            except ModuleNotFoundError as exc:
                if exc.name == module_name:
                    log(f"stage {stage}: skipped (module {module_name} is not available)")
                    stage_results[stage] = {"skipped": "module missing"}
                    continue
                log(f"stage {stage}: import failed")
                log(traceback.format_exc())
                stage_results[stage] = {"error": "import failed"}
                continue
            except Exception:
                log(f"stage {stage}: import failed")
                log(traceback.format_exc())
                stage_results[stage] = {"error": "import failed"}
                continue
            try:
                counts = mod.run(force=force, limit=limit, log=log)
                stage_results[stage] = counts
                log(f"stage {stage}: done {json.dumps(counts, sort_keys=True, default=str)}")
            except Exception:
                log(f"stage {stage}: failed")
                log(traceback.format_exc())
                stage_results[stage] = {"error": "stage failed"}
        log("run_corpus: finished")
    finally:
        log.close()
    return stage_results


def print_status(out: Callable[[str], None] = print) -> dict:
    manifest = store.read(store.MANIFEST)
    baseline = store.read(store.BASELINE)

    kinds = Counter(r.get("kind", "unknown") for r in manifest)
    statuses = Counter(r.get("status", "unknown") for r in baseline)

    functions = {r["id"]: r for r in manifest if r.get("kind") == "function"}
    refactors = {r["id"]: r for r in manifest if r.get("kind") == "refactor"}

    def repo_for(rec: dict) -> str | None:
        kind = rec.get("kind")
        if kind == "function":
            return rec.get("repo")
        if kind == "refactor":
            func = functions.get(rec.get("function"))
            return func.get("repo") if func else None
        if kind == "mutant":
            ref = refactors.get(rec.get("refactor"))
            return repo_for(ref) if ref else None
        return None

    per_repo: dict[str, Counter] = {}
    for rec in manifest:
        repo = repo_for(rec)
        if repo is None:
            continue
        counter = per_repo.setdefault(repo, Counter())
        counter[f"kind_{rec.get('kind')}"] += 1
    refactor_repo = {r["id"]: repo_for(r) for r in manifest if r.get("kind") == "refactor"}
    mutant_repo = {r["id"]: repo_for(r) for r in manifest if r.get("kind") == "mutant"}
    for rec in baseline:
        item_id = rec.get("id")
        repo = refactor_repo.get(item_id) or mutant_repo.get(item_id)
        if repo is None:
            continue
        per_repo.setdefault(repo, Counter())[f"status_{rec.get('status')}"] += 1

    out("manifest kinds:")
    for kind in ["function", "refactor", "mutant", *sorted(k for k in kinds if k not in {"function", "refactor", "mutant"})]:
        out(f"  {kind}: {kinds.get(kind, 0)}")
    out("baseline statuses:")
    for status in [*BASELINE_STATUSES, *sorted(s for s in statuses if s not in BASELINE_STATUSES)]:
        out(f"  {status}: {statuses.get(status, 0)}")
    out("per repo:")
    for repo in sorted(per_repo):
        c = per_repo[repo]
        parts = [
            f"functions={c.get('kind_function', 0)}",
            f"refactors={c.get('kind_refactor', 0)}",
            f"mutants={c.get('kind_mutant', 0)}",
        ]
        for status in BASELINE_STATUSES:
            parts.append(f"{status}={c.get(f'status_{status}', 0)}")
        out(f"  {repo}: {' '.join(parts)}")
    if not per_repo:
        out("  (none)")
    return {
        "kinds": dict(kinds),
        "baseline": dict(statuses),
        "repos": {repo: dict(counter) for repo, counter in per_repo.items()},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.run_corpus")
    sub = parser.add_subparsers(dest="command")
    all_p = sub.add_parser("all", help="run corpus stages in order")
    all_p.add_argument("--limit", type=int, default=None)
    all_p.add_argument("--force", action="store_true")
    all_p.add_argument("--stages", default=None)
    sub.add_parser("status", help="print manifest and baseline counts")
    args = parser.parse_args(argv)
    if args.command == "status":
        print_status()
        return 0
    stages = _parse_stages(getattr(args, "stages", None))
    run_all(
        stages=stages,
        force=bool(getattr(args, "force", False)),
        limit=getattr(args, "limit", None),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

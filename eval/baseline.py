"""Run covering repo tests against refactor and mutant diffs (CONTRACTS 12)."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable

from eval import clone, proc, store

ITEM_TIMEOUT_S = 300
GIT_TIMEOUT_S = 60

_PYTEST_PLUGIN = r'''
import json
import sys

import pytest


def _normalize_nodeid(nodeid):
    text = str(nodeid)
    if "::" in text:
        path, rest = text.split("::", 1)
        return path.replace("\\", "/") + "::" + rest
    return text.replace("\\", "/")


class _Collector:
    def __init__(self):
        self.results = {}
        self.collect_errors = []

    def pytest_runtest_logreport(self, report):
        nid = _normalize_nodeid(report.nodeid)
        if report.when == "call":
            if report.failed:
                self.results[nid] = "failed"
            elif report.skipped:
                self.results.setdefault(nid, "skipped")
            else:
                self.results.setdefault(nid, "passed")
        elif report.when in ("setup", "teardown"):
            if report.failed:
                self.results[nid] = "error"
            elif report.skipped:
                self.results.setdefault(nid, "skipped")

    def pytest_collectreport(self, report):
        if report.failed:
            self.collect_errors.append(_normalize_nodeid(report.nodeid))


def main():
    out = sys.argv[1]
    collector = _Collector()
    args = ["-q", "--tb=no"]
    args.extend(sys.argv[2:])
    rc = pytest.main(args, plugins=[collector])
    with open(out, "w", encoding="utf-8") as f:
        json.dump(
            {
                "returncode": int(rc),
                "results": collector.results,
                "collect_errors": collector.collect_errors,
            },
            f,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def base_cache_path() -> Path:
    return store.BASELINE.parent / "base_tests.jsonl"


def _normalize_nodeid(nodeid: str) -> str:
    return proc.normalize_nodeid(nodeid)


def _tail(text: str, limit: int = 1000) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[-limit:]


def resolve_diff_path(value: str) -> Path | None:
    p = Path(value)
    if p.is_absolute():
        return p if p.exists() else None
    for candidate in (store.EVAL_DIR / p, store.EVAL_DIR.parent / p):
        if candidate.exists():
            return candidate
    return None


def _run_pytest(py: Path, repo_dir: Path, nodeids: list[str], timeout_s: float) -> dict:
    work = repo_dir.parent
    out_path = work / "pytest_report.json"
    if out_path.exists():
        out_path.unlink()
    env = proc.clean_env()
    cmd = [str(py), "-c", _PYTEST_PLUGIN, str(out_path), *proc.pytest_collection_args(repo_dir), *nodeids]
    try:
        result = proc.run_command(cmd, cwd=repo_dir, env=env, timeout_s=timeout_s)
    except subprocess.TimeoutExpired as exc:
        output = exc.output if isinstance(exc.output, str) else ""
        return {"timed_out": True, "returncode": None, "results": {}, "collect_errors": [], "output": output}
    except OSError as exc:
        return {"timed_out": False, "returncode": None, "results": {}, "collect_errors": [], "output": str(exc), "start_error": str(exc)}
    output = result.stdout or ""
    report = None
    if out_path.exists():
        try:
            report = json.loads(out_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            report = None
    if report is None:
        return {"timed_out": False, "returncode": result.returncode, "results": {}, "collect_errors": [], "output": output}
    return {
        "timed_out": False,
        "returncode": report.get("returncode"),
        "results": report.get("results", {}),
        "collect_errors": report.get("collect_errors", []),
        "output": output,
    }


def classify_run(run_report: dict, nodeids: list[str]) -> tuple[set[str], str | None]:
    if run_report.get("timed_out"):
        return set(nodeids), None
    if run_report.get("start_error"):
        return set(), run_report["start_error"]
    results = run_report.get("results", {})
    failed = {_normalize_nodeid(nid) for nid, outcome in results.items() if outcome in ("failed", "error")}
    for cerr in run_report.get("collect_errors", []):
        cerr = _normalize_nodeid(cerr)
        matched = [nid for nid in nodeids if nid == cerr or nid.startswith(cerr + "::")]
        if matched:
            failed.update(matched)
        else:
            failed.add(cerr)
    rc = run_report.get("returncode")
    if rc in (0, 1):
        if rc == 1 and not failed:
            return failed, "pytest rc=1 with no failed node ids"
        return failed, None
    if failed:
        return failed, None
    return failed, f"pytest rc={rc}"


def _apply_diff(repo_dir: Path, diff_path: Path) -> str | None:
    # Clones hold upstream LF bytes; a diff checked out or written on Windows may carry CRLF.
    fd, lf_path = tempfile.mkstemp(suffix=".diff")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(diff_path.read_bytes().replace(b"\r\n", b"\n"))
        result = proc.run_command(
            ["git", "apply", "--whitespace=nowarn", lf_path],
            cwd=repo_dir,
            env=proc.clean_env(),
            timeout_s=GIT_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"git apply failed: {exc}"
    finally:
        try:
            os.unlink(lf_path)
        except OSError:
            pass
    if result.returncode != 0:
        return f"git apply rc={result.returncode}: {_tail(result.stdout)}"
    return None


def _base_record(function_id: str, run_report: dict, nodeids: list[str], elapsed_s: float) -> dict:
    if run_report.get("timed_out"):
        return {"id": function_id, "status": "error", "failed": [], "elapsed_s": elapsed_s, "detail": "base tests timed out"}
    failed, error = classify_run(run_report, nodeids)
    if error is not None:
        return {"id": function_id, "status": "error", "failed": [], "elapsed_s": elapsed_s, "detail": error}
    return {"id": function_id, "status": "ok", "failed": sorted(failed), "elapsed_s": elapsed_s}


def _process_item(
    kind: str,
    rec: dict,
    functions: dict[str, dict],
    refactors: dict[str, dict],
    base_cache: dict[str, dict],
    *,
    log: Callable[[str], None],
) -> tuple[str, list[str], str]:
    item_id = rec["id"]
    if kind == "mutant":
        ref_id = rec.get("refactor")
        ref_rec = refactors.get(ref_id)
        if ref_rec is None:
            return "error", [], f"unknown refactor {ref_id}"
        function_id = ref_rec.get("function")
    else:
        function_id = rec.get("function")
    func = functions.get(function_id)
    if func is None:
        return "error", [], f"unknown function {function_id}"
    repo_name = func["repo"]
    commit = func["commit"]
    nodeids = [_normalize_nodeid(n) for n in func.get("tests", [])]
    if not nodeids:
        return "error", [], "function has no covering tests"
    repo_dir = store.repo_dir(repo_name)
    py = store.venv_python(repo_name)
    if not (repo_dir / ".git").exists():
        return "error", [], f"clone missing at {repo_dir}"
    if not py.exists():
        return "error", [], f"venv python missing at {py}"
    if not clone.is_cloned(repo_dir, commit):
        return "error", [], f"clone is not at pinned commit {commit}"

    try:
        base = base_cache.get(function_id)
        if base is None:
            clone.restore_clone(repo_dir, log)
            t0 = time.monotonic()
            base_run = _run_pytest(py, repo_dir, nodeids, ITEM_TIMEOUT_S)
            base = _base_record(function_id, base_run, nodeids, round(time.monotonic() - t0, 3))
            store.upsert(base_cache_path(), [base])
            base_cache[function_id] = base
            if base["status"] == "ok":
                log(f"baseline {function_id}: base tests ok ({len(base['failed'])}/{len(nodeids)} failing on base)")
            else:
                log(f"baseline {function_id}: base tests error: {base.get('detail', '')}")
        if base.get("status") != "ok":
            return "error", [], base.get("detail", "base tests error")

        diff_value = rec.get("diff")
        if not diff_value:
            return "apply_failed", [], "record has no diff path"
        diff_path = resolve_diff_path(diff_value)
        if diff_path is None:
            return "apply_failed", [], f"diff file not found: {diff_value}"

        clone.restore_clone(repo_dir, log)
        apply_error = _apply_diff(repo_dir, diff_path)
        if apply_error is not None:
            return "apply_failed", [], apply_error

        ref_run = _run_pytest(py, repo_dir, nodeids, ITEM_TIMEOUT_S)
        if ref_run.get("timed_out"):
            failures = set(nodeids)
        else:
            failures, error = classify_run(ref_run, nodeids)
            if error is not None:
                return "error", [], error
        base_failed = set(base.get("failed", []))
        new_failures = sorted(failures - base_failed)
        if set(nodeids) <= base_failed:
            return "base_fail", new_failures, ""
        if new_failures:
            return "caught", new_failures, ""
        return "pass", [], ""
    except Exception as exc:
        return "error", [], f"{type(exc).__name__}: {exc}"
    finally:
        clone.restore_clone(repo_dir, log)


def run(
    *,
    force: bool = False,
    limit: int | None = None,
    log: Callable[[str], None] = print,
) -> dict:
    manifest = store.read(store.MANIFEST)
    functions = {r["id"]: r for r in manifest if r.get("kind") == "function"}
    refactors = {r["id"]: r for r in manifest if r.get("kind") == "refactor"}
    mutants = {r["id"]: r for r in manifest if r.get("kind") == "mutant"}
    items: list[tuple[str, dict]] = [("refactor", rec) for rec in sorted(refactors.values(), key=lambda r: r["id"])]
    items.extend(("mutant", rec) for rec in sorted(mutants.values(), key=lambda r: r["id"]))

    existing = {r["id"] for r in store.read(store.BASELINE)}
    base_cache = {} if force else {r["id"]: r for r in store.read(base_cache_path())}
    results: dict[str, str] = {}
    counts = {
        "total": len(items),
        "processed": 0,
        "skipped": 0,
        "pass": 0,
        "caught": 0,
        "base_fail": 0,
        "apply_failed": 0,
        "error": 0,
        "results": results,
    }

    for kind, rec in items:
        if limit is not None and counts["processed"] >= limit:
            break
        item_id = rec["id"]
        if not force and item_id in existing:
            counts["skipped"] += 1
            results[item_id] = "skipped"
            continue
        counts["processed"] += 1
        t0 = time.monotonic()
        status, failed, detail = _process_item(
            kind,
            rec,
            functions,
            refactors,
            base_cache,
            log=log,
        )
        elapsed_s = round(time.monotonic() - t0, 3)
        record = {"id": item_id, "status": status, "failed": sorted(failed), "elapsed_s": elapsed_s}
        store.upsert(store.BASELINE, [record])
        existing.add(item_id)
        results[item_id] = status
        counts[status] = counts.get(status, 0) + 1
        suffix = f" ({len(failed)} new failing tests)" if failed else ""
        if detail:
            suffix += f" [{detail[:300]}]"
        log(f"baseline {item_id}: {status}{suffix} in {elapsed_s:.1f}s")
    return counts

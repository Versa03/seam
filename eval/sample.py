"""Sample covered module-level functions from cloned repos (CONTRACTS 12)."""
from __future__ import annotations

import ast
import json
import random
import subprocess
import time
import tokenize
from pathlib import Path, PurePosixPath
from typing import Callable

from eval import clone, proc, store

TARGET_FUNCTIONS = 120
PER_REPO_CAP = 20
SAMPLE_SEED = 1729
MIN_LINES = 8
MAX_LINES = 80
SAMPLE_TIMEOUT_S = 1200
COVERAGE_TIMEOUT_S = 300

SKIP_DIRS = {
    "test",
    "tests",
    "doc",
    "docs",
    "vendor",
    "vendored",
    "_vendor",
    "node_modules",
    ".venv",
    "venv",
    "site-packages",
    "build",
    "dist",
}


def _tail(text: str, limit: int = 2000) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[-limit:]


def is_skipped_path(relpath: str) -> bool:
    p = PurePosixPath(relpath.replace("\\", "/"))
    if p.suffix != ".py":
        return True
    parts = p.parts
    if not parts:
        return True
    if any(part.lower() in SKIP_DIRS for part in parts[:-1]):
        return True
    name = parts[-1]
    low = name.lower()
    if low in {"conftest.py", "setup.py"}:
        return True
    if low.startswith("test_") or low.endswith("_test.py") or low == "tests.py":
        return True
    return False


def clean_context(ctx: str) -> str:
    for suffix in ("|run", "|setup", "|teardown"):
        if ctx.endswith(suffix):
            return ctx[: -len(suffix)]
    return ctx


def _body_lines(node: ast.FunctionDef) -> set[int]:
    lines: set[int] = set()
    for stmt in node.body:
        end = stmt.end_lineno or stmt.lineno
        lines.update(range(stmt.lineno, end + 1))
    return lines


def candidate_functions(repo_name: str, commit: str, repo_dir: Path, cov_data: dict) -> list[dict]:
    files = cov_data.get("files", {}) if isinstance(cov_data, dict) else {}
    records: list[dict] = []
    seen_ids: set[str] = set()
    for fname in sorted(files):
        entry = files[fname] or {}
        raw = str(fname).replace("\\", "/")
        p = Path(fname)
        if p.is_absolute():
            try:
                rel = p.resolve().relative_to(repo_dir.resolve()).as_posix()
            except ValueError:
                continue
            abs_path = p
        else:
            rel = PurePosixPath(raw).as_posix()
            abs_path = repo_dir / rel
        if is_skipped_path(rel) or not abs_path.exists():
            continue
        try:
            with tokenize.open(str(abs_path)) as f:
                source = f.read()
            tree = ast.parse(source, filename=str(abs_path))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue

        contexts = entry.get("contexts", {}) or {}
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            start = node.lineno
            end = node.end_lineno or start
            lines = end - start + 1
            if lines < MIN_LINES or lines > MAX_LINES:
                continue
            body = _body_lines(node)
            tests: set[str] = set()
            for line in body:
                for ctx in contexts.get(str(line), []) or []:
                    cleaned = clean_context(str(ctx))
                    if cleaned:
                        tests.add(proc.normalize_nodeid(cleaned))
            if not tests:
                continue
            func_id = f"{repo_name}::{rel}::{node.name}"
            if func_id in seen_ids:
                continue
            seen_ids.add(func_id)
            records.append(
                {
                    "id": func_id,
                    "repo": repo_name,
                    "commit": commit,
                    "path": rel,
                    "qualname": node.name,
                    "start": start,
                    "end": end,
                    "lines": lines,
                    "tests": sorted(tests)[:20],
                }
            )
    records.sort(key=lambda r: r["id"])
    return records


def select_functions(
    candidates_by_repo: dict[str, list[dict]],
    *,
    target: int = TARGET_FUNCTIONS,
    per_repo_cap: int = PER_REPO_CAP,
    seed: int = SAMPLE_SEED,
) -> list[dict]:
    rng = random.Random(seed)
    order = list(candidates_by_repo.keys())
    pools: dict[str, list[dict]] = {}
    for repo in order:
        pool = sorted(candidates_by_repo[repo], key=lambda r: r["id"])
        rng.shuffle(pool)
        pools[repo] = pool
    counts = {repo: 0 for repo in order}
    selected: list[dict] = []
    active = [repo for repo in order if pools[repo]]
    while len(selected) < target:
        progressed = False
        for repo in active:
            if len(selected) >= target:
                break
            if counts[repo] >= per_repo_cap or not pools[repo]:
                continue
            selected.append(pools[repo].pop())
            counts[repo] += 1
            progressed = True
        if not progressed:
            break
    selected.sort(key=lambda r: r["id"])
    return selected


def run_suite_and_coverage(name: str, spec: dict, repo_dir: Path, py: Path, log: Callable[[str], None]) -> dict:
    work = repo_dir.parent
    cov_data_file = work / "coverage.data"
    cov_json_file = work / "coverage.json"
    for p in (cov_data_file, cov_json_file):
        if p.exists():
            p.unlink()
    env = proc.clean_env({"COVERAGE_FILE": str(cov_data_file)})
    cmd = [
        str(py),
        "-m",
        "pytest",
        "-q",
        *proc.pytest_collection_args(repo_dir),
        f"--cov={spec['package']}",
        "--cov-branch",
        "--cov-context=test",
        "--cov-fail-under=0",
        str(spec["tests"]),
    ]
    t0 = time.monotonic()
    try:
        result = proc.run_command(cmd, cwd=repo_dir, env=env, timeout_s=SAMPLE_TIMEOUT_S)
        rc = result.returncode
        output = result.stdout or ""
    except subprocess.TimeoutExpired as exc:
        rc = None
        output = exc.output if isinstance(exc.output, str) else ""
        log(f"sample {name}: pytest timed out after {SAMPLE_TIMEOUT_S}s")
    except OSError as exc:
        log(f"sample {name}: pytest could not start: {exc}")
        return {"status": "failed", "reason": str(exc)}
    pytest_s = round(time.monotonic() - t0, 1)
    if rc == 0:
        suite = "pass"
    elif rc == 1:
        suite = "tests_failed"
    elif rc is None:
        suite = "timeout"
    else:
        suite = f"error(rc={rc})"
    summary = ""
    for line in reversed(output.splitlines()):
        if line.strip():
            summary = line.strip()
            break
    log(f"sample {name}: pytest {suite} in {pytest_s}s ({summary[:300]})")

    if not cov_data_file.exists():
        log(f"sample {name}: no coverage data produced")
        return {"status": "failed", "reason": f"no coverage data (pytest {suite})", "suite": suite, "pytest_rc": rc}

    cov_cmd = [str(py), "-m", "coverage", "json", "--show-contexts", "--fail-under=0", "-o", str(cov_json_file)]
    try:
        cproc = proc.run_command(cov_cmd, cwd=repo_dir, env=env, timeout_s=COVERAGE_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"sample {name}: coverage json failed: {exc}")
        return {"status": "failed", "reason": f"coverage json failed: {exc}", "suite": suite, "pytest_rc": rc}
    if not cov_json_file.exists():
        detail = _tail(cproc.stdout, 500)
        log(f"sample {name}: coverage json rc={cproc.returncode}: {detail}")
        return {"status": "failed", "reason": f"coverage json rc={cproc.returncode}", "suite": suite, "pytest_rc": rc}
    if cproc.returncode != 0:
        log(f"sample {name}: coverage json rc={cproc.returncode} (using report anyway)")
    try:
        data = json.loads(cov_json_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log(f"sample {name}: could not parse coverage json: {exc}")
        return {"status": "failed", "reason": f"bad coverage json: {exc}", "suite": suite, "pytest_rc": rc}
    return {"status": "ok", "suite": suite, "pytest_rc": rc, "coverage": data, "pytest_s": pytest_s}


def run(
    *,
    force: bool = False,
    limit: int | None = None,
    log: Callable[[str], None] = print,
    repos_path: Path | None = None,
) -> dict:
    specs = clone.load_repos(repos_path)
    existing_funcs = [r for r in store.read(store.MANIFEST) if r.get("kind") == "function"]
    existing_repos = {r.get("repo") for r in existing_funcs}
    existing_commits: dict[str, set[str]] = {}
    for rec in existing_funcs:
        existing_commits.setdefault(rec.get("repo"), set()).add(rec.get("commit"))
    if limit is not None:
        specs = specs[:limit]

    results: dict[str, dict] = {}
    counts = {
        "total": len(specs),
        "ok": 0,
        "failed": 0,
        "skipped": 0,
        "sampled": 0,
        "total_functions": len(existing_funcs),
        "repos": results,
    }

    to_process: list[dict] = []
    for spec in specs:
        name = spec["name"]
        if not force and name in existing_repos and existing_commits.get(name) == {spec["commit"]}:
            results[name] = {
                "status": "skipped",
                "functions": sum(1 for r in existing_funcs if r.get("repo") == name),
            }
            counts["skipped"] += 1
            log(f"sample {name}: skipped (already in manifest)")
        else:
            to_process.append(spec)

    candidates_by_repo: dict[str, list[dict]] = {}
    processed_ok: set[str] = set()
    for spec in to_process:
        name = spec["name"]
        repo_dir = store.repo_dir(name)
        py = store.venv_python(name)
        if not (repo_dir / ".git").exists():
            results[name] = {"status": "failed", "reason": "clone missing"}
            counts["failed"] += 1
            log(f"sample {name}: failed: clone missing at {repo_dir}")
            continue
        if not py.exists():
            results[name] = {"status": "failed", "reason": "venv python missing"}
            counts["failed"] += 1
            log(f"sample {name}: failed: venv python missing at {py}")
            continue
        try:
            outcome = run_suite_and_coverage(name, spec, repo_dir, py, log)
        except Exception as exc:
            outcome = {"status": "failed", "reason": str(exc)}
        if outcome["status"] != "ok":
            results[name] = {
                "status": "failed",
                "reason": outcome.get("reason", "suite failed"),
                "suite": outcome.get("suite"),
            }
            counts["failed"] += 1
            log(f"sample {name}: failed: {outcome.get('reason')}")
            continue
        cands = candidate_functions(name, spec["commit"], repo_dir, outcome["coverage"])
        candidates_by_repo[name] = cands
        processed_ok.add(name)
        counts["ok"] += 1
        results[name] = {
            "status": "ok",
            "suite": outcome["suite"],
            "pytest_rc": outcome["pytest_rc"],
            "candidates": len(cands),
            "sampled": 0,
        }
        log(f"sample {name}: {len(cands)} candidate functions (suite {outcome['suite']})")

    kept_existing = [r for r in existing_funcs if r.get("repo") not in processed_ok]
    remaining = max(0, TARGET_FUNCTIONS - len(kept_existing))
    selected = select_functions(
        candidates_by_repo,
        target=remaining,
        per_repo_cap=PER_REPO_CAP,
        seed=SAMPLE_SEED,
    )
    for rec in selected:
        results[rec["repo"]]["sampled"] += 1
    counts["sampled"] = len(selected)
    combined = kept_existing + selected
    counts["total_functions"] = len(combined)
    if processed_ok:
        store.replace_kind("function", combined, path=store.MANIFEST)
    log(f"sample: selected {len(selected)} functions; manifest has {len(combined)} function records")
    return counts

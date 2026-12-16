"""Record store for the eval corpus (docs/CONTRACTS.md section 12). Orchestrator owns this file.

Every stage reads and rewrites whole JSONL files atomically. Stages run one at a time in one
process (eval/run_corpus.py), so there is a single writer.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterable

EVAL_DIR = Path(__file__).resolve().parent
MANIFEST = EVAL_DIR / "manifest.jsonl"  # kind = function | refactor | mutant
BASELINE = EVAL_DIR / "results" / "baseline.jsonl"
WORK = EVAL_DIR / ".work"  # clones and venvs, never committed
LOGS = EVAL_DIR / "logs"


def read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write(path: Path, records: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        for rec in records:
            f.write(json.dumps(rec, sort_keys=True, ensure_ascii=True) + "\n")
    os.replace(tmp, path)


def replace_kind(kind: str, records: Iterable[dict], path: Path = MANIFEST) -> None:
    """Rewrite every record of one kind, keep the others, order by (kind, id)."""
    kept = [r for r in read(path) if r.get("kind") != kind]
    new = [dict(r, kind=kind) for r in records]
    write(path, sorted(kept + new, key=lambda r: (r["kind"], r["id"])))


def upsert(path: Path, records: Iterable[dict], key: str = "id") -> None:
    """Insert or replace records by key. Used for resumable per-item results such as the baseline."""
    merged = {r[key]: r for r in read(path)}
    for rec in records:
        merged[rec[key]] = rec
    write(path, (merged[k] for k in sorted(merged)))


def repo_dir(name: str) -> Path:
    """The clone of one corpus repo at its pinned commit."""
    return WORK / name / "repo"


def venv_python(name: str) -> Path:
    """The interpreter of the per-repo venv that has the repo, pytest and pytest-cov installed."""
    venv = WORK / name / "venv"
    return venv / "Scripts" / "python.exe" if os.name == "nt" else venv / "bin" / "python"

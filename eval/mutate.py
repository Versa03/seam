"""Mutate stage of the eval corpus (docs/CONTRACTS.md section 12).

For each importing refactor, apply one seeded mutant (tools.mutants) to the
refactored function and record a unified diff against the pinned base file,
so the diff applies directly to the clone.
"""
from __future__ import annotations

import ast
import random
import re
import textwrap
from pathlib import Path

from eval import store
from eval.refactor import _unified_diff, read_source, safe_id, split_lines
from tools.mutants import generate


def _mutants_dir() -> Path:
    return store.MANIFEST.parent / "mutants"


def _resolve_diff(diff_value: str, *subdirs: str) -> Path | None:
    p = Path(diff_value)
    if p.is_absolute():
        return p if p.exists() else None
    candidates = [store.MANIFEST.parent / p]
    for sub in subdirs:
        candidates.append(store.MANIFEST.parent / sub / p.name)
    for cand in candidates:
        if cand.exists():
            return cand
    return None


def _apply_diff(original_text: str, diff_text: str) -> str:
    """Apply a unified diff (as produced by difflib) to text in memory."""
    orig_lines = split_lines(original_text)
    out: list[str] = []
    pos = 0
    lines = split_lines(diff_text)
    i = 0
    hunk_re = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
    while i < len(lines):
        line = lines[i]
        match = hunk_re.match(line)
        if not match:
            i += 1
            continue
        old_start = int(match.group(1))
        # Copy unchanged lines before this hunk (old_start is 1-based;
        # a start of 0 means an empty range anchored before line 1).
        target = old_start - 1 if old_start > 0 else 0
        if target < pos:
            raise ValueError("diff hunks overlap or are out of order")
        out.extend(orig_lines[pos:target])
        pos = target
        i += 1
        while i < len(lines) and not hunk_re.match(lines[i]):
            hunk_line = lines[i]
            if hunk_line.startswith("\\"):
                i += 1
                continue
            if hunk_line.startswith(" "):
                if pos >= len(orig_lines) or orig_lines[pos] != hunk_line[1:]:
                    raise ValueError("context line does not match the base file")
                out.append(orig_lines[pos])
                pos += 1
            elif hunk_line.startswith("-"):
                if pos >= len(orig_lines) or orig_lines[pos] != hunk_line[1:]:
                    raise ValueError("removed line does not match the base file")
                pos += 1
            elif hunk_line.startswith("+"):
                out.append(hunk_line[1:])
            elif hunk_line == "":
                # difflib emits an empty context line as a single space,
                # but tolerate a bare empty line as context too.
                if pos < len(orig_lines) and orig_lines[pos] == "":
                    out.append("")
                    pos += 1
                else:
                    raise ValueError("unexpected empty line in diff hunk")
            else:
                break
            i += 1
    out.extend(orig_lines[pos:])
    return "\n".join(out) + ("\n" if original_text.endswith("\n") or out else "")


def _find_function(tree: ast.Module, qualname: str):
    scope: ast.AST = tree
    node = None
    for part in qualname.split("."):
        body = getattr(scope, "body", [])
        node = next((s for s in body if getattr(s, "name", None) == part), None)
        if node is None:
            return None
        scope = node
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return node
    return None


def _splice_function(module_src: str, qualname: str, new_func_src: str) -> str:
    tree = ast.parse(module_src)
    node = _find_function(tree, qualname)
    if node is None:
        raise ValueError(f"{qualname!r} not found in module")
    lines = split_lines(module_src)
    indent_line = lines[node.lineno - 1]
    indent = indent_line[: len(indent_line) - len(indent_line.lstrip())]
    dedented = textwrap.dedent(new_func_src).strip("\n")
    indented = textwrap.indent(dedented, indent, predicate=lambda l: bool(l.strip()))
    new_lines = lines[: node.lineno - 1] + split_lines(indented) + lines[node.end_lineno:]
    return "\n".join(new_lines) + "\n"


def _splice_mutant(candidate, refactored_src: str, qualname: str) -> str:
    mutant_tree = ast.parse(candidate.source)
    mutant_node = _find_function(mutant_tree, qualname)
    if mutant_node is None:
        raise ValueError("mutated function not found in mutant source")
    segment = ast.get_source_segment(candidate.source, mutant_node)
    if segment is None:
        segment = ast.unparse(mutant_node)
    return _splice_function(refactored_src, qualname, segment)


def run(*, force: bool = False, limit: int | None = None, log=print) -> dict:
    counts = {"refactors": 0, "mutants": 0, "skipped": 0, "failed": 0, "no_mutants": 0}
    records = store.read(store.MANIFEST)
    functions = {r["id"]: r for r in records if r.get("kind") == "function"}
    refactors = [r for r in records if r.get("kind") == "refactor"]
    all_mutants = [r for r in records if r.get("kind") == "mutant"]
    by_refactor: dict[str, list[dict]] = {}
    for rec in all_mutants:
        by_refactor.setdefault(rec.get("refactor", ""), []).append(rec)
    refactor_to_function = {r["id"]: r.get("function", "") for r in refactors}

    out_dir = _mutants_dir()
    processed = 0
    for rec in refactors:
        rid = rec["id"]
        existing = by_refactor.get(rid, [])
        if not rec.get("imports"):
            counts["skipped"] += 1
            continue
        if existing and not force:
            counts["skipped"] += 1
            continue
        if limit is not None and processed >= limit:
            break
        processed += 1
        counts["refactors"] += 1
        try:
            fid = rec.get("function", "")
            func = functions.get(fid)
            if func is None:
                log(f"{rid}: unknown function {fid!r}")
                counts["failed"] += 1
                continue
            rel_path = func["path"]
            qualname = func["qualname"]
            base_path = store.repo_dir(func["repo"]) / rel_path
            if not base_path.exists():
                log(f"{rid}: base file not in clone: {base_path}")
                counts["failed"] += 1
                continue
            try:
                base_src, crlf = read_source(base_path)
            except (OSError, UnicodeError, SyntaxError, LookupError) as exc:
                log(f"{rid}: cannot read base file: {exc}")
                counts["failed"] += 1
                continue
            diff_path = _resolve_diff(rec.get("diff", ""), "refactors")
            if diff_path is None:
                log(f"{rid}: refactor diff not found: {rec.get('diff')!r}")
                counts["failed"] += 1
                continue
            try:
                diff_text = diff_path.read_text(encoding="utf-8")
                refactored_src = _apply_diff(base_src, diff_text)
            except (OSError, UnicodeError, ValueError, SyntaxError) as exc:
                log(f"{rid}: cannot apply refactor diff: {exc}")
                counts["failed"] += 1
                continue

            try:
                candidates = generate(refactored_src, qualname)
            except Exception as exc:
                log(f"{rid}: mutant generation failed: {exc}")
                counts["failed"] += 1
                continue
            if not candidates:
                log(f"{rid}: no mutant operator applies")
                counts["no_mutants"] += 1
                continue

            viable = []
            for cand in candidates:
                try:
                    mutant_src = _splice_mutant(cand, refactored_src, qualname)
                except (ValueError, SyntaxError) as exc:
                    log(f"{rid}: cannot splice mutant for {cand.operator}: {exc}")
                    continue
                if split_lines(mutant_src) == split_lines(base_src):
                    continue
                viable.append((cand, mutant_src))
            if not viable:
                log(f"{rid}: no mutant operator applies")
                counts["no_mutants"] += 1
                continue

            used_ops = set()
            for m in all_mutants:
                m_ref = m.get("refactor", "")
                if m_ref < rid and refactor_to_function.get(m_ref, "") == fid and "operator" in m:
                    used_ops.add(m["operator"])
            preferred = [(c, s) for c, s in viable if c.operator not in used_ops]
            pool = preferred or viable
            rng = random.Random(f"1729:{rid}")
            chosen, mutant_src = rng.choice(pool)

            base_lines = split_lines(base_src)
            mutant_lines = split_lines(mutant_src)
            diff_text = _unified_diff(base_lines, mutant_lines, rel_path, crlf)
            if not diff_text:
                log(f"{rid}: mutant diff is empty")
                counts["no_mutants"] += 1
                continue

            fname = f"{safe_id(rid)}__m1.diff"
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / fname).write_text(diff_text, encoding="utf-8", newline="\n")
            new_rec = {
                "id": f"{rid}#m1",
                "refactor": rid,
                "operator": chosen.operator,
                "diff": f"eval/mutants/{fname}",
            }
            all_mutants = [m for m in all_mutants if m.get("refactor") != rid] + [new_rec]
            by_refactor[rid] = [new_rec]
            # Explicit path: replace_kind's default manifest was bound at definition time.
            store.replace_kind("mutant", all_mutants, path=store.MANIFEST)
            counts["mutants"] += 1
        except Exception as exc:
            log(f"{rid}: unexpected error: {type(exc).__name__}: {exc}")
            counts["failed"] += 1
            continue

    return counts

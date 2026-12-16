"""Refactor stage of the eval corpus (docs/CONTRACTS.md section 12).

For each sampled function, ask the model (via seam_diff.llm) for three refactors,
validate them, splice each over the original span, check the spliced module
still imports, and record a unified diff against the pinned base.
"""
from __future__ import annotations

import ast
import difflib
import os
import re
import subprocess
import sys
import textwrap
import tokenize
from pathlib import Path

from eval import store
from seam_diff import config as seam_config
from seam_diff.llm import KEY_ENV, LLMError, client_from_env
from seam_diff.model import Config

TEMPERATURES = (0.2, 0.7, 1.0)
GENERATOR = "fireworks-router"
PROMPT_IDEA = (
    "Refactor this Python function for readability and modern idioms. "
    "Preserve its behavior exactly: same return values, same exceptions, "
    "same side effects, same signature and name. "
    "Return only the complete function in one ```python block."
)
IDENTICAL_NUDGE = (
    "That reply is the original code unchanged. Make at least one readability or "
    "modern-idiom improvement while preserving behavior exactly, and return the complete function."
)


def safe_id(value: str) -> str:
    """Filesystem-safe form of a manifest id."""
    return re.sub(r"[^0-9A-Za-z_.-]+", "_", value).strip("_")


def _refactors_dir() -> Path:
    # Derived from the manifest location so tests can redirect the whole eval tree.
    return store.MANIFEST.parent / "refactors"


def _imports_block(module_src: str) -> str:
    try:
        tree = ast.parse(module_src)
    except SyntaxError:
        return ""
    parts = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            parts.append(ast.unparse(node))
    return "\n".join(parts)


def _module_name(rel_path: str) -> str:
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p not in ("", ".")]
    if parts and parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1] == "__init__.py":
        parts = parts[:-1]
    elif parts and parts[-1].endswith(".py"):
        parts[-1] = parts[-1][:-3]
    return ".".join(parts)


def _strip_think(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    # An unclosed think block runs to the end of the reply.
    text = re.sub(r"<think>.*", "", text, flags=re.DOTALL | re.IGNORECASE)
    return text


def _extract_blocks(text: str) -> list[str]:
    text = _strip_think(text)
    blocks = [
        m.group(1).strip("\n")
        for m in re.finditer(r"```(?:python|py)?[ \t]*\r?\n(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    ]
    return blocks or [text.strip("\n")]


def split_lines(text: str) -> list[str]:
    """Split on LF only, matching ast line numbers; form feeds and U+2028 stay in-line."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def read_source(path: Path) -> tuple[str, bool]:
    """Read Python source honoring PEP 263 cookies; return (normalized text, used_crlf)."""
    raw = path.read_bytes()
    with tokenize.open(path) as f:
        text = f.read()
    return text, b"\r\n" in raw


def _unified_diff(old_lines: list[str], new_lines: list[str], rel_path: str, crlf: bool = False) -> str:
    rel = rel_path.replace("\\", "/")
    raw = list(difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=f"a/{rel}",
        tofile=f"b/{rel}",
        lineterm="",
    ))
    if not raw:
        return ""
    eol = "\r" if crlf else ""
    parts = []
    for index, line in enumerate(raw):
        if index < 2 or line.startswith("@@"):
            parts.append(line + "\n")
        else:
            parts.append(line + eol + "\n")
    return "".join(parts)


def _signature_key(args: ast.arguments) -> tuple:
    def names(items) -> tuple:
        return tuple(a.arg for a in items)

    kw_defaults = tuple(d is not None for d in args.kw_defaults)
    return (
        names(args.posonlyargs),
        names(args.args),
        args.vararg.arg if args.vararg else None,
        names(args.kwonlyargs),
        args.kwarg.arg if args.kwarg else None,
        len(args.defaults),
        kw_defaults,
    )


def _parse_original(orig_src: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    try:
        tree = ast.parse(textwrap.dedent(orig_src))
    except SyntaxError:
        return None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return node
    return None


def _validate(
    code: str, orig: ast.FunctionDef | ast.AsyncFunctionDef
) -> tuple[str, ast.FunctionDef | ast.AsyncFunctionDef | None]:
    """Return (reason, new_func); reason is '' when the reply is acceptable."""
    dedented = textwrap.dedent(code).strip("\n")
    try:
        tree = ast.parse(dedented)
    except SyntaxError as exc:
        return f"does not parse: {exc}", None
    if len(tree.body) != 1 or not isinstance(tree.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
        return "reply must define exactly one top-level function and nothing else", None
    new = tree.body[0]
    if type(new) is not type(orig):
        return "function kind changed (def vs async def)", None
    if new.decorator_list:
        return "reply must not have decorators", None
    if new.name != orig.name:
        return f"function renamed {orig.name!r} -> {new.name!r}", None
    if _signature_key(new.args) != _signature_key(orig.args):
        return "parameter list changed", None
    # The reply must not add imports the original function did not have.
    orig_imports = {
        ast.dump(n, include_attributes=False)
        for n in ast.walk(orig)
        if isinstance(n, (ast.Import, ast.ImportFrom))
    }
    for n in ast.walk(new):
        if isinstance(n, (ast.Import, ast.ImportFrom)) and ast.dump(n, include_attributes=False) not in orig_imports:
            return "reply adds an import", None
    return "", new


def _best_reply(text: str, orig: ast.FunctionDef | ast.AsyncFunctionDef):
    blocks = _extract_blocks(text)
    for code in reversed(blocks):
        reason, new_func = _validate(code, orig)
        if reason == "":
            return reason, new_func, code
    code = blocks[-1]
    reason, new_func = _validate(code, orig)
    return reason, new_func, code


def _chat(client, messages, temperature: float, log, label: str):
    """One model call; FireworksClient already retries transient errors."""
    try:
        return client.chat(messages, max_tokens=4096, temperature=temperature)
    except LLMError as exc:
        log(f"{label}: model call failed: {exc}")
        return None


def _indent_of(lines: list[str]) -> str:
    for line in lines:
        if line.strip():
            return line[: len(line) - len(line.lstrip())]
    return ""


def _check_imports(repo_name: str, rel_path: str, spliced_text: str, log) -> bool:
    repo = store.repo_dir(repo_name)
    target = repo / rel_path
    if not target.exists():
        return False
    original_bytes = target.read_bytes()
    python = store.venv_python(repo_name)
    if not python.exists():
        python = Path(sys.executable)
    env = dict(os.environ)
    env.pop(KEY_ENV, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    existing = env.get("PYTHONPATH", "")
    path_root = repo
    rel_parts = rel_path.replace("\\", "/").split("/")
    if rel_parts and rel_parts[0] == "src":
        path_root = repo / "src"
    env["PYTHONPATH"] = str(path_root) + (os.pathsep + existing if existing else "")
    module = _module_name(rel_path)
    try:
        target.write_text(spliced_text, encoding="utf-8", newline="\n")
        result = subprocess.run(
            [str(python), "-c", f"import {module}"],
            cwd=str(repo),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return result.returncode == 0
    except Exception as exc:  # subprocess errors, timeouts
        log(f"import check for {module} failed to run: {exc}")
        return False
    finally:
        target.write_bytes(original_bytes)


def _refactor_function(rec: dict, todo: list[int], client, log) -> tuple[list[dict], int]:
    fid = rec["id"]
    repo_name = rec["repo"]
    rel_path = rec["path"]
    start, end = int(rec["start"]), int(rec["end"])
    target = store.repo_dir(repo_name) / rel_path
    if not target.exists():
        log(f"{fid}: file not in clone: {target}")
        return [], 1
    try:
        module_src, crlf = read_source(target)
    except (OSError, UnicodeError, SyntaxError, LookupError) as exc:
        log(f"{fid}: cannot read {rel_path}: {exc}")
        return [], 1
    lines = split_lines(module_src)
    orig_lines = lines[start - 1:end]
    orig_src = "\n".join(orig_lines)
    orig = _parse_original(orig_src)
    if orig is None:
        log(f"{fid}: original function does not parse")
        return [], 1
    orig_dump = ast.dump(orig, include_attributes=False)
    indent = _indent_of(orig_lines)
    imports_block = _imports_block(module_src)

    prompt_parts = [PROMPT_IDEA, ""]
    if imports_block:
        prompt_parts += [
            "The module already has these imports (read-only context; "
            "do not add any imports, the reply must contain only the function):",
            "",
            "```python",
            imports_block,
            "```",
            "",
        ]
    prompt_parts += ["The function to refactor:", "", "```python", orig_src, "```", ""]
    messages = [{"role": "user", "content": "\n".join(prompt_parts)}]

    out_dir = _refactors_dir()
    new_records: list[dict] = []
    failures = 0
    for k in todo:
        temperature = TEMPERATURES[k - 1]
        label = f"{fid}#r{k}"
        reply = _chat(client, messages, temperature, log, label)
        if reply is None:
            failures += 1
            continue
        reason, new_func, code = _best_reply(reply.text, orig)
        if reason == "" and ast.dump(new_func, include_attributes=False) == orig_dump:
            log(f"{label}: reply is identical to the original; retrying once at a higher temperature")
            hotter = min(1.0, temperature + 0.3) if temperature < 1.0 else 1.0
            nudge = messages + [
                {"role": "assistant", "content": reply.text},
                {"role": "user", "content": IDENTICAL_NUDGE},
            ]
            reply = _chat(client, nudge, hotter, log, label)
            if reply is None:
                failures += 1
                continue
            reason, new_func, code = _best_reply(reply.text, orig)
            if reason == "" and ast.dump(new_func, include_attributes=False) == orig_dump:
                reason = "reply is identical to the original"
        if reason:
            log(f"{label}: rejected: {reason}")
            failures += 1
            continue

        new_src = textwrap.dedent(code).strip("\n")
        indented = textwrap.indent(new_src, indent, predicate=lambda line: bool(line.strip()))
        new_lines = split_lines(indented)
        spliced_lines = lines[:start - 1] + new_lines + lines[end:]
        spliced_text = "\n".join(spliced_lines) + "\n"
        diff_text = _unified_diff(lines, spliced_lines, rel_path, crlf)

        imports_ok = _check_imports(repo_name, rel_path, spliced_text, log)

        fname = f"{safe_id(fid)}__r{k}.diff"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / fname).write_text(diff_text, encoding="utf-8", newline="\n")
        new_records.append({
            "id": f"{fid}#r{k}",
            "function": fid,
            "model": reply.model,
            "generator": GENERATOR,
            "diff": f"eval/refactors/{fname}",
            "imports": bool(imports_ok),
        })
    return new_records, failures


def run(*, force: bool = False, limit: int | None = None, log=print, client=None) -> dict:
    counts = {"functions": 0, "refactors": 0, "skipped": 0, "failed": 0}
    if client is None:
        client = client_from_env(seam_config.fast_model(Config()))
    if client is None:
        log("no FIREWORKS_API_KEY, refactor stage skipped")
        return counts

    records = store.read(store.MANIFEST)
    functions = [r for r in records if r.get("kind") == "function"]
    all_refactors = [r for r in records if r.get("kind") == "refactor"]
    by_function: dict[str, list[dict]] = {}
    for rec in all_refactors:
        by_function.setdefault(rec.get("function", ""), []).append(rec)

    processed = 0
    for rec in functions:
        fid = rec["id"]
        existing = by_function.get(fid, [])
        done_ks = {r["id"].rsplit("#r", 1)[-1] for r in existing} if not force else set()
        todo = [k for k in (1, 2, 3) if str(k) not in done_ks]
        if not todo:
            counts["skipped"] += 1
            continue
        if limit is not None and processed >= limit:
            break
        processed += 1
        counts["functions"] += 1

        try:
            new_records, failures = _refactor_function(rec, todo, client, log)
        except Exception as exc:
            log(f"{fid}: unexpected error: {type(exc).__name__}: {exc}")
            counts["failed"] += 1
            continue
        counts["failed"] += failures
        if force and existing:
            all_refactors = [r for r in all_refactors if r.get("function") != fid]
            existing = []
        kept = list(existing) + new_records
        counts["refactors"] += len(new_records)
        if force or new_records:
            all_refactors = [r for r in all_refactors if r.get("function") != fid] + kept
            by_function[fid] = kept
            # Pass the path explicitly: store.replace_kind's default was bound at
            # definition time, so monkeypatching store.MANIFEST would not redirect it.
            store.replace_kind("refactor", all_refactors, path=store.MANIFEST)

    return counts

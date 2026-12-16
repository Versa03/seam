"""Pairs functions between two git refs. CONTRACTS section 7."""
from __future__ import annotations

import ast
import copy
import difflib
import io
import re
import subprocess
import tokenize
from dataclasses import dataclass, replace
from pathlib import Path

from .model import CallableKind, FunctionPair, SignatureCompat, Span


@dataclass
class _Func:
    node: ast.AST
    qualname: str
    name: str
    kind: CallableKind
    span: Span
    src: str
    unparse: str
    sig: tuple[tuple[str, str, bool], ...]


def _git(repo: Path, *args: str) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=True,
    )
    return proc.stdout


def _decode_source(raw: bytes) -> str:
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
    except (SyntaxError, UnicodeError, LookupError):
        encoding = "utf-8"
    return raw.decode(encoding, errors="replace")


def _is_staticmethod(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Name) and target.id == "staticmethod":
            return True
        if isinstance(target, ast.Attribute) and target.attr == "staticmethod":
            return True
    return False


def _is_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Name) and target.id == "overload":
            return True
        if isinstance(target, ast.Attribute) and target.attr == "overload":
            return True
    return False


def _kind(node: ast.FunctionDef | ast.AsyncFunctionDef, in_class: bool) -> CallableKind:
    if isinstance(node, ast.AsyncFunctionDef):
        return "async"
    if in_class:
        return "staticmethod" if _is_staticmethod(node) else "method"
    return "function"


def _signature(args: ast.arguments) -> tuple[tuple[str, str, bool], ...]:
    posonly = list(getattr(args, "posonlyargs", []))
    pos = posonly + list(args.args)
    pos_kind = {id(a): "posonly" for a in posonly}
    pos_kind.update({id(a): "pos" for a in args.args})
    defaults = [None] * (len(pos) - len(args.defaults)) + list(args.defaults)
    params = [
        (a.arg, pos_kind[id(a)], d is not None) for a, d in zip(pos, defaults)
    ]
    params += [(a.arg, "kwonly", d is not None) for a, d in zip(args.kwonlyargs, args.kw_defaults)]
    if args.vararg:
        params.append((args.vararg.arg, "vararg", False))
    if args.kwarg:
        params.append((args.kwarg.arg, "kwarg", False))
    return tuple(params)


def _slice_src(
    lines: list[str], start: int, end: int, def_lineno: int, col_offset: int
) -> str:
    """Def text with the def's own indentation removed from each indented line."""
    def_line = lines[def_lineno - 1] if def_lineno - 1 < len(lines) else ""
    pad = def_line[:col_offset]
    if not pad or not pad.isspace():
        pad = " " * col_offset
    return "\n".join(
        ln[len(pad) :] if ln.startswith(pad) else ln for ln in lines[start - 1 : end]
    )


def _add(
    out: dict[str, _Func],
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    qualname: str,
    in_class: bool,
    lines: list[str],
) -> None:
    decorators = [d.lineno for d in node.decorator_list]
    start = min([node.lineno, *decorators])
    end = node.end_lineno or node.lineno
    src = _slice_src(lines, start, end, node.lineno, node.col_offset)
    out[qualname] = _Func(
        node=node,
        qualname=qualname,
        name=node.name,
        kind=_kind(node, in_class),
        span=Span(start=start, end=end),
        src=src,
        unparse=ast.unparse(node),
        sig=_signature(node.args),
    )


def _split_lines(text: str) -> list[str]:
    """Split on the line breaks the Python tokenizer honors; str.splitlines
    also breaks on \\u2028, \\x0b and \\x0c inside string literals."""
    return re.split(r"\r\n|\r|\n", text)


def _functions(raw: bytes) -> dict[str, _Func] | None:
    """Top-level functions and one-class-deep methods; None when unparseable."""
    try:
        tree = ast.parse(raw)
    except (SyntaxError, ValueError):
        try:
            tree = ast.parse(_decode_source(raw))
        except (SyntaxError, ValueError):
            return None
    lines = _split_lines(_decode_source(raw))
    out: dict[str, _Func] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not _is_overload(node):
                _add(out, node, node.name, False, lines)
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if not _is_overload(sub):
                        _add(out, sub, f"{node.name}.{sub.name}", True, lines)
    return out


def _dump(node: ast.AST) -> str:
    node = copy.deepcopy(node)
    body = getattr(node, "body", None)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        node.body = body[1:]
    return ast.dump(node, include_attributes=False)


_POS_KINDS = ("posonly", "pos")


def _sig_compat(old: tuple, new: tuple) -> SignatureCompat:
    if old == new:
        return "same"
    op = [p for p in old if p[1] in _POS_KINDS]
    np_ = [p for p in new if p[1] in _POS_KINDS]
    okw = [p for p in old if p[1] == "kwonly"]
    nkw = [p for p in new if p[1] == "kwonly"]

    ok = len(np_) >= len(op) and all(
        o[0] == n[0]
        and not (o[1] == "pos" and n[1] == "posonly")
        and not (o[2] and not n[2])
        for o, n in zip(op, np_)
    )
    extra = np_[len(op) :]
    old_kw = {p[0] for p in okw}
    # A keyword-only parameter may become positional-or-keyword: keyword callers still bind it.
    promoted = {p[0]: p for p in extra if p[1] == "pos" and p[0] in old_kw}
    if ok and (
        any(not p[2] and p[0] not in promoted for p in extra)
        or (extra and any(p[1] == "vararg" for p in old))
    ):
        ok = False
    if ok:
        by_name = {**promoted, **{p[0]: p for p in nkw}}
        ok = all(
            (n := by_name.get(o[0])) is not None and not (o[2] and not n[2])
            for o in okw
        ) and all(p[0] in old_kw or p[2] for p in nkw)
    if ok:
        for kind in ("vararg", "kwarg"):
            if any(p[1] == kind for p in old) and not any(
                p[1] == kind for p in new
            ):
                ok = False
                break
    return "compatible" if ok else "breaking"


def complexity(node: ast.AST) -> int:
    count = 1
    for n in ast.walk(node):
        if isinstance(n, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp)):
            count += 1
        elif isinstance(n, ast.BoolOp):
            count += len(n.values) - 1
        elif isinstance(n, ast.comprehension):
            count += len(n.ifs)
        elif isinstance(n, ast.match_case):
            count += 1
    return count


def _make_pair(
    qualname: str,
    path: str,
    old_path: str | None,
    status: str,
    old: _Func | None,
    new: _Func | None,
) -> FunctionPair:
    head = new if new is not None else old
    assert head is not None
    return FunctionPair(
        id=f"{path}::{qualname}",
        path=path,
        old_path=old_path,
        qualname=qualname,
        old_src=old.src if old else None,
        new_src=new.src if new else None,
        old_span=old.span if old else None,
        new_span=new.span if new else None,
        status=status,  # type: ignore[arg-type]
        signature_compat=(
            _sig_compat(old.sig, new.sig) if old is not None and new is not None else None
        ),
        callable_kind=head.kind,
        complexity=complexity(head.node),
    )


def _parse_name_status(raw: bytes) -> list[tuple[str | None, str | None]]:
    """NUL-delimited `git diff --name-status -z` records."""
    tokens = [t for t in raw.split(b"\0") if t]
    changes: list[tuple[str | None, str | None]] = []
    i = 0
    while i < len(tokens):
        status = tokens[i].decode("utf-8", errors="replace")
        i += 1
        letter = status[:1]
        if letter in ("R", "C") and i + 1 < len(tokens):
            old = tokens[i].decode("utf-8", errors="replace")
            new = tokens[i + 1].decode("utf-8", errors="replace")
            i += 2
            changes.append((old, new))
        elif letter in ("A", "D", "M", "T", "U", "X", "B") and i < len(tokens):
            path = tokens[i].decode("utf-8", errors="replace")
            i += 1
            changes.append((None, path) if letter == "A" else (path, None) if letter == "D" else (path, path))
        else:
            # Unrecognized record shape; skip defensively.
            continue
    return changes


def pair_functions(repo: Path, base: str, head: str) -> list[FunctionPair]:
    repo = Path(repo)
    out = _git(
        repo,
        "-c",
        "core.quotePath=false",
        "diff",
        "--name-status",
        "-M",
        "-z",
        base,
        head,
        "--",
        "*.py",
    )
    changes = _parse_name_status(out)

    pairs: list[FunctionPair] = []
    unmatched_old: list[tuple[str, _Func]] = []
    unmatched_new: list[tuple[str, _Func]] = []

    for old_path, new_path in changes:
        old_funcs = (
            _functions(_git(repo, "show", f"{base}:{old_path}")) if old_path else {}
        )
        new_funcs = (
            _functions(_git(repo, "show", f"{head}:{new_path}")) if new_path else {}
        )
        if old_funcs is None or new_funcs is None:
            continue
        for qualname in sorted(set(old_funcs) | set(new_funcs)):
            o = old_funcs.get(qualname)
            n = new_funcs.get(qualname)
            if o is not None and n is not None:
                status = "skipped" if _dump(o.node) == _dump(n.node) else "modified"
                renamed = old_path != new_path
                pairs.append(
                    _make_pair(
                        qualname,
                        new_path or old_path or "",
                        old_path if renamed else None,
                        status,
                        o,
                        n,
                    )
                )
            elif o is not None:
                unmatched_old.append((old_path or "", o))
            else:
                unmatched_new.append((new_path or "", n))  # type: ignore[arg-type]

    taken: set[int] = set()
    for opath, o in unmatched_old:
        best_i: int | None = None
        best_ratio = -1.0
        for i, (npath, n) in enumerate(unmatched_new):
            if i in taken or npath == opath or n.qualname != o.qualname:
                continue
            ratio = difflib.SequenceMatcher(None, o.unparse, n.unparse).ratio()
            if ratio >= 0.6 and ratio > best_ratio:
                best_ratio = ratio
                best_i = i
        if best_i is not None:
            taken.add(best_i)
            npath, n = unmatched_new[best_i]
            pairs.append(
                _make_pair(n.qualname, npath, opath, "moved", o, n)
            )
        else:
            pairs.append(_make_pair(o.qualname, opath, None, "deleted", o, None))

    for i, (npath, n) in enumerate(unmatched_new):
        if i in taken:
            continue
        pairs.append(_make_pair(n.qualname, npath, None, "new", None, n))

    _queue_callers(pairs)
    pairs.sort(key=lambda p: p.id)
    return pairs


def _bare_calls(src: str | None) -> set[str]:
    if not src:
        return set()
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return set()
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            names.add(n.func.id)
    return names


def _has_private_part(qualname: str) -> bool:
    return any(part.startswith("_") for part in qualname.split("."))


def _queue_callers(pairs: list[FunctionPair]) -> None:
    by_path: dict[str, list[FunctionPair]] = {}
    for p in pairs:
        by_path.setdefault(p.path, []).append(p)
    for path, members in by_path.items():
        helpers = sorted(
            p.qualname
            for p in members
            if p.status == "modified"
            and "." not in p.qualname
            and p.qualname.startswith("_")
        )
        if not helpers:
            continue
        helper_set = set(helpers)
        for p in members:
            if p.status != "skipped" or _has_private_part(p.qualname):
                continue
            called = _bare_calls(p.new_src) & helper_set
            if called:
                idx = pairs.index(p)
                pairs[idx] = replace(p, status="modified", queued_via=sorted(called)[0])

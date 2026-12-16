"""Seeded mutation operators for differential review of Python functions."""

from __future__ import annotations

import ast
import copy
from dataclasses import dataclass


OPERATORS = (
    "boundary_flip",
    "drop_none_guard",
    "exc_type_swap",
    "sorted_key_swap",
    "int_float_div",
    "early_return_reorder",
    "default_arg_change",
    "strip_variant",
)


@dataclass(frozen=True)
class Mutant:
    operator: str
    site: int
    line: int
    source: str


def generate(module_src: str, function: str) -> list[Mutant]:
    tree = ast.parse(module_src)
    target = _find_function(tree, function)
    base_dump = ast.dump(tree)
    paths = _path_map(tree)

    mutants: list[Mutant] = []
    for operator in OPERATORS:
        collect = _COLLECTORS[operator]
        apply = _APPLIERS[operator]
        site = 0
        for desc in collect(target, paths):
            mutated = copy.deepcopy(tree)
            line = apply(mutated, desc)
            if line is None:
                continue
            source = ast.unparse(mutated)
            try:
                compile(source, "<mutant>", "exec")
            except (SyntaxError, ValueError):
                continue
            if ast.dump(ast.parse(source)) == base_dump:
                continue
            mutants.append(Mutant(operator, site, line, source))
            site += 1
    return mutants


def _find_function(tree: ast.Module, dotted: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    scope: ast.AST = tree
    node: ast.AST | None = None
    for part in dotted.split("."):
        body = getattr(scope, "body", [])
        node = next((stmt for stmt in body if getattr(stmt, "name", None) == part), None)
        if node is None:
            raise ValueError(f"{dotted!r} not found in module")
        scope = node
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        raise ValueError(f"{dotted!r} is not a function")
    return node


def _path_map(root: ast.AST) -> dict[int, tuple]:
    """Map id(node) to its child-index path so a copied tree can be addressed the same way."""
    paths: dict[int, tuple] = {}

    def visit(node: ast.AST, path: tuple) -> None:
        paths[id(node)] = path
        for field, value in ast.iter_fields(node):
            if isinstance(value, list):
                for index, item in enumerate(value):
                    if isinstance(item, ast.AST):
                        visit(item, path + ((field, index),))
            elif isinstance(value, ast.AST):
                visit(value, path + ((field, None),))

    visit(root, ())
    return paths


def _resolve(root: ast.AST, path: tuple) -> ast.AST:
    node = root
    for field, index in path:
        value = getattr(node, field)
        node = value if index is None else value[index]
    return node


def _parent_and_key(root: ast.AST, path: tuple) -> tuple[ast.AST, str, int | None]:
    parent = _resolve(root, path[:-1])
    field, index = path[-1]
    return parent, field, index


_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def _walk_body(target: ast.FunctionDef | ast.AsyncFunctionDef):
    """Walk nodes inside target.body without entering nested scopes or lambdas."""
    for stmt in target.body:
        yield from _walk_no_scope(stmt)


def _walk_no_scope(node: ast.AST):
    if isinstance(node, _SCOPE_NODES):
        return
    yield node
    for child in ast.iter_child_nodes(node):
        yield from _walk_no_scope(child)


def _body_nodes(target: ast.FunctionDef | ast.AsyncFunctionDef):
    yield target
    yield from _walk_body(target)


# --- boundary_flip -------------------------------------------------------

_FLIP = {
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
}


def _collect_boundary(target: ast.AST, paths: dict[int, tuple]) -> list[tuple]:
    found = []
    for node in _walk_body(target):
        if isinstance(node, ast.Compare):
            for index, op in enumerate(node.ops):
                if type(op) in _FLIP:
                    found.append((paths[id(node)], index))
    return found


def _apply_boundary(tree: ast.AST, desc: tuple) -> int:
    path, index = desc
    node = _resolve(tree, path)
    node.ops[index] = _FLIP[type(node.ops[index])]()
    return node.lineno


# --- drop_none_guard -----------------------------------------------------

def _is_none(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _is_len_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "len"
        and len(node.args) == 1
    )


def _is_zero(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value == 0 and not isinstance(node.value, bool)


def _is_guard_test(test: ast.AST) -> bool:
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return True
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        op = test.ops[0]
        left, right = test.left, test.comparators[0]
        if isinstance(op, (ast.Is, ast.IsNot)):
            return _is_none(left) or _is_none(right)
        if isinstance(op, ast.Eq):
            return (_is_len_call(left) and _is_zero(right)) or (
                _is_len_call(right) and _is_zero(left)
            )
    return False


def _collect_drop_guard(target: ast.AST, paths: dict[int, tuple]) -> list[tuple]:
    return [
        paths[id(node)]
        for node in _walk_body(target)
        if isinstance(node, ast.If)
        and not node.orelse
        and node.body
        and isinstance(node.body[-1], (ast.Return, ast.Raise))
        and _is_guard_test(node.test)
    ]


def _apply_drop_guard(tree: ast.AST, path: tuple) -> int:
    parent, field, index = _parent_and_key(tree, path)
    seq = getattr(parent, field)
    node = seq[index]
    del seq[index]
    # An emptied orelse would change `if cond: ... else: <guard>` into `if cond: ...`
    # (dropping the branch), so leave it empty rather than inserting pass.
    if not seq and field != "orelse":
        seq.append(ast.Pass())
    return node.lineno


# --- exc_type_swap -------------------------------------------------------

_EXC_SWAP = {
    "ValueError": "TypeError",
    "TypeError": "ValueError",
    "KeyError": "IndexError",
    "IndexError": "KeyError",
    "RuntimeError": "ValueError",
}


def _raised_name(node: ast.Raise) -> ast.Name | None:
    exc = node.exc
    if isinstance(exc, ast.Name):
        return exc
    if isinstance(exc, ast.Call) and isinstance(exc.func, ast.Name):
        return exc.func
    return None


def _collect_exc(target: ast.AST, paths: dict[int, tuple]) -> list[tuple]:
    return [
        paths[id(node)]
        for node in _walk_body(target)
        if isinstance(node, ast.Raise) and _raised_name(node) is not None
    ]


def _apply_exc(tree: ast.AST, path: tuple) -> int:
    node = _resolve(tree, path)
    name = _raised_name(node)
    name.id = _EXC_SWAP.get(name.id, "RuntimeError")
    return node.lineno


# --- sorted_key_swap -----------------------------------------------------

def _is_sort_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "sorted"
    return isinstance(func, ast.Attribute) and func.attr == "sort"


def _collect_sorted(target: ast.AST, paths: dict[int, tuple]) -> list[tuple]:
    return [paths[id(node)] for node in _walk_body(target) if _is_sort_call(node)]


def _apply_sorted(tree: ast.AST, path: tuple) -> int | None:
    node = _resolve(tree, path)
    for index, keyword in enumerate(node.keywords):
        if keyword.arg == "key":
            del node.keywords[index]
            return node.lineno
    for keyword in node.keywords:
        if keyword.arg != "reverse":
            continue
        value = keyword.value
        if isinstance(value, ast.Constant) and isinstance(value.value, (bool, int)):
            keyword.value = ast.Constant(value=not bool(value.value))
            return node.lineno
        return None
    node.keywords.append(ast.keyword(arg="reverse", value=ast.Constant(value=True)))
    return node.lineno


# --- int_float_div -------------------------------------------------------

_DIV_SWAP = {ast.FloorDiv: ast.Div, ast.Div: ast.FloorDiv}


def _collect_div(target: ast.AST, paths: dict[int, tuple]) -> list[tuple]:
    found = []
    for node in _walk_body(target):
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.FloorDiv)):
            found.append(paths[id(node)])
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, (ast.Div, ast.FloorDiv)):
            found.append(paths[id(node)])
    return found


def _apply_div(tree: ast.AST, path: tuple) -> int:
    node = _resolve(tree, path)
    node.op = _DIV_SWAP[type(node.op)]()
    return node.lineno


# --- early_return_reorder ------------------------------------------------

def _is_return_if(stmt: ast.AST) -> bool:
    return (
        isinstance(stmt, ast.If)
        and not stmt.orelse
        and bool(stmt.body)
        and isinstance(stmt.body[-1], ast.Return)
    )


def _collect_reorder(target: ast.AST, paths: dict[int, tuple]) -> list[tuple]:
    found = []
    for node in _body_nodes(target):
        for field in ("body", "orelse", "finalbody"):
            seq = getattr(node, field, None)
            if not isinstance(seq, list):
                continue
            for index in range(len(seq) - 1):
                if _is_return_if(seq[index]) and _is_return_if(seq[index + 1]):
                    found.append((paths[id(seq[index])], index))
    return found


def _apply_reorder(tree: ast.AST, desc: tuple) -> int:
    path, index = desc
    parent, field, _ = _parent_and_key(tree, path)
    seq = getattr(parent, field)
    line = seq[index].lineno
    seq[index], seq[index + 1] = seq[index + 1], seq[index]
    return line


# --- default_arg_change --------------------------------------------------

_NO_DEFAULT = object()


def _new_default(value: object) -> object:
    # bool is a subclass of int, so it has to be checked first.
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if isinstance(value, float):
        return value + 1.0
    if isinstance(value, str):
        return value + "x" if value else "x"
    if value is None:
        return 0
    return _NO_DEFAULT


def _collect_defaults(target: ast.AST, paths: dict[int, tuple]) -> list[tuple]:
    args = target.args
    defaults = list(args.defaults) + [d for d in args.kw_defaults if d is not None]
    return [paths[id(node)] for node in defaults if isinstance(node, ast.Constant)]


def _apply_default(tree: ast.AST, path: tuple) -> int | None:
    parent, field, index = _parent_and_key(tree, path)
    seq = getattr(parent, field)
    node = seq[index]
    value = _new_default(node.value)
    if value is _NO_DEFAULT:
        return None
    seq[index] = ast.Constant(value=value)
    return node.lineno


# --- strip_variant -------------------------------------------------------

_STRIP_SWAP = {
    "strip": "rstrip",
    "rstrip": "lstrip",
    "lstrip": "strip",
    "lower": "casefold",
    "casefold": "lower",
}


def _collect_strip(target: ast.AST, paths: dict[int, tuple]) -> list[tuple]:
    return [
        paths[id(node)]
        for node in _walk_body(target)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _STRIP_SWAP
    ]


def _apply_strip(tree: ast.AST, path: tuple) -> int:
    node = _resolve(tree, path)
    node.func.attr = _STRIP_SWAP[node.func.attr]
    return node.lineno


_COLLECTORS = {
    "boundary_flip": _collect_boundary,
    "drop_none_guard": _collect_drop_guard,
    "exc_type_swap": _collect_exc,
    "sorted_key_swap": _collect_sorted,
    "int_float_div": _collect_div,
    "early_return_reorder": _collect_reorder,
    "default_arg_change": _collect_defaults,
    "strip_variant": _collect_strip,
}

_APPLIERS = {
    "boundary_flip": _apply_boundary,
    "drop_none_guard": _apply_drop_guard,
    "exc_type_swap": _apply_exc,
    "sorted_key_swap": _apply_sorted,
    "int_float_div": _apply_div,
    "early_return_reorder": _apply_reorder,
    "default_arg_change": _apply_default,
    "strip_variant": _apply_strip,
}

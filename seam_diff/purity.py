"""Static purity gate. CONTRACTS section 7."""
from __future__ import annotations

import ast

from .model import FunctionPair, PurityFlag, PurityReport, Reason, Span

_IO_ROOTS = {
    "os",
    "subprocess",
    "socket",
    "shutil",
    "pathlib",
    "requests",
    "httpx",
    "urllib",
    "http",
    "logging",
    "tempfile",
    "io",
}
_TIME_ROOTS = {"time", "uuid", "secrets", "random"}
_TIME_ATTRS = {"now", "utcnow", "today"}
_BUILTIN_IO = {
    "open",
    "print",
    "input",
    "exec",
    "eval",
    "compile",
    "__import__",
    "Path",
}
_FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPE_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_COMP_TYPES = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


class _Scope:
    """One lexical scope: import/alias bindings, io-instance names, locals."""

    __slots__ = (
        "parent",
        "bindings",
        "io_names",
        "time_names",
        "locals_",
        "is_module",
        "is_class",
    )

    def __init__(
        self, parent: "_Scope | None", is_module: bool = False, is_class: bool = False
    ) -> None:
        self.parent = parent
        self.bindings: dict[str, str] = {}
        self.io_names: set[str] = set()
        self.time_names: set[str] = set()
        self.locals_: set[str] = set()
        self.is_module = is_module
        self.is_class = is_class


def _enclosing_scope(scope: _Scope | None) -> _Scope | None:
    while scope is not None and scope.is_class:
        scope = scope.parent
    return scope


def _unwrap(expr: ast.AST) -> ast.AST:
    while isinstance(expr, ast.NamedExpr):
        expr = expr.value
    return expr


def _lookup(scope: _Scope | None, name: str) -> tuple[_Scope | None, str, str | None]:
    """Walk the scope chain. Returns (scope, kind, dotted) where kind is one of
    binding, io, time, local, none."""
    s = scope
    while s is not None:
        if name in s.io_names:
            return s, "io", None
        if name in s.time_names:
            return s, "time", None
        if name in s.bindings:
            return s, "binding", s.bindings[name]
        if name in s.locals_:
            return s, "local", None
        s = s.parent
    return None, "none", None


def _binding_rank(dotted: str) -> int:
    reason = _classify_dotted(dotted)
    if reason == Reason.IO_STATIC:
        return 2
    if reason == Reason.TIME_OR_RANDOM:
        return 1
    return 0


def _set_binding(sc: _Scope, name: str, dotted: str) -> None:
    """Flow-insensitive in the conservative direction: never replace an impure
    binding with a pure one."""
    old = sc.bindings.get(name)
    if old is None or _binding_rank(dotted) >= _binding_rank(old):
        sc.bindings[name] = dotted


def _walrus_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    stack = [node]
    while stack:
        n = stack.pop()
        if isinstance(n, _SCOPE_TYPES):
            continue
        if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
            names.add(n.target.id)
        stack.extend(ast.iter_child_nodes(n))
    return names


def _params_into(sc: _Scope, args: ast.arguments) -> None:
    all_args = [
        *getattr(args, "posonlyargs", ()),
        *args.args,
        *args.kwonlyargs,
    ]
    for a in all_args:
        sc.locals_.add(a.arg)
    if args.vararg:
        sc.locals_.add(args.vararg.arg)
    if args.kwarg:
        sc.locals_.add(args.kwarg.arg)


def _collect(body: list[ast.AST], sc: _Scope) -> None:
    """First pass: locals, import bindings, global/nonlocal declarations."""
    declared: set[str] = set()
    stack = list(reversed(body))
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            sc.locals_.add(n.name)
            continue
        if isinstance(n, ast.Lambda):
            continue
        if isinstance(n, _COMP_TYPES):
            sc.locals_.update(_walrus_names(n))
            continue
        if isinstance(n, (ast.Global, ast.Nonlocal)):
            declared.update(n.names)
        elif isinstance(n, ast.Import):
            for a in n.names:
                if a.asname:
                    _set_binding(sc, a.asname, a.name)
                else:
                    top = a.name.split(".")[0]
                    _set_binding(sc, top, top)
        elif isinstance(n, ast.ImportFrom):
            mod = n.module or ""
            if n.level:
                mod = "." * n.level + mod
            for a in n.names:
                if a.name == "*":
                    continue
                name = a.asname or a.name
                _set_binding(sc, name, f"{mod}.{a.name}" if mod else a.name)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            sc.locals_.add(n.id)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            sc.locals_.add(n.name)
        elif isinstance(n, ast.MatchAs) and n.name:
            sc.locals_.add(n.name)
        elif isinstance(n, ast.MatchStar) and n.name:
            sc.locals_.add(n.name)
        elif isinstance(n, ast.MatchMapping) and n.rest:
            sc.locals_.add(n.rest)
        stack.extend(reversed(list(ast.iter_child_nodes(n))))
    sc.locals_ -= declared


def _target_names(t: ast.AST):
    if isinstance(t, ast.Name):
        yield t.id
    elif isinstance(t, (ast.Tuple, ast.List)):
        for e in t.elts:
            yield from _target_names(e)
    elif isinstance(t, ast.Starred):
        yield from _target_names(t.value)


def _root_dotted(expr: ast.AST, scope: _Scope) -> tuple[str | None, str]:
    """Resolve a Name/Attribute chain. tag is binding, io, local, name, other."""
    attrs: list[str] = []
    expr = _unwrap(expr)
    while isinstance(expr, ast.Attribute):
        attrs.append(expr.attr)
        expr = _unwrap(expr.value)
    attrs.reverse()
    if not isinstance(expr, ast.Name):
        return None, "other"
    _, kind, val = _lookup(scope, expr.id)
    if kind == "binding":
        return ".".join([val, *attrs]), "binding"
    if kind == "io":
        return None, "io"
    if kind == "time":
        return None, "time"
    if kind == "local":
        return None, "local"
    return ".".join([expr.id, *attrs]), "name"


def _alias_dotted(value: ast.AST, scope: _Scope) -> str | None:
    """Dotted path a plain assignment aliases, e.g. `x = os.path`."""
    value = _unwrap(value)
    if isinstance(value, ast.Name):
        _, kind, val = _lookup(scope, value.id)
        if kind == "binding":
            return val
        if kind == "none" and value.id in _BUILTIN_IO:
            return f"builtins.{value.id}"
        return None
    if isinstance(value, ast.Attribute):
        d, tag = _root_dotted(value, scope)
        return d if tag in ("binding", "name") else None
    return None


def _collect_aliases(body: list[ast.AST], sc: _Scope) -> None:
    """Second pass: `x = os` aliases and `p = Path(...)` io-instance names."""
    stack = list(reversed(body))
    while stack:
        n = stack.pop()
        if isinstance(n, _SCOPE_TYPES):
            continue
        if isinstance(n, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            if isinstance(n, ast.Assign):
                targets = n.targets
            else:
                targets = [n.target]
            value = _unwrap(n.value) if n.value is not None else None
            if isinstance(value, ast.Call):
                r = _call_reason(value, sc)
                if r in (Reason.IO_STATIC, Reason.TIME_OR_RANDOM):
                    for t in targets:
                        for name in _target_names(t):
                            if r == Reason.IO_STATIC:
                                sc.io_names.add(name)
                            else:
                                sc.time_names.add(name)
            elif value is not None:
                _, tag = _root_dotted(value, sc)
                if tag in ("io", "time"):
                    for t in targets:
                        for name in _target_names(t):
                            if tag == "io":
                                sc.io_names.add(name)
                            else:
                                sc.time_names.add(name)
                else:
                    d = _alias_dotted(value, sc)
                    if d:
                        for t in targets:
                            for name in _target_names(t):
                                _set_binding(sc, name, d)
        stack.extend(reversed(list(ast.iter_child_nodes(n))))


def _build_scope(
    node: ast.AST, parent: _Scope | None, is_module: bool = False
) -> _Scope:
    sc = _Scope(
        _enclosing_scope(parent),
        is_module=is_module,
        is_class=isinstance(node, ast.ClassDef),
    )
    args = getattr(node, "args", None)
    if args is not None:
        _params_into(sc, args)
    if isinstance(node, ast.Lambda):
        body = [node.body]
    elif isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        body = node.body
    else:
        body = []
    _collect(body, sc)
    _collect_aliases(body, sc)
    return sc


def _build_comp_scope(node: ast.AST, parent: _Scope) -> _Scope:
    sc = _Scope(_enclosing_scope(parent))
    for gen in node.generators:  # type: ignore[attr-defined]
        for name in _target_names(gen.target):
            sc.locals_.add(name)
    return sc


def _classify_dotted(d: str) -> Reason | None:
    parts = d.split(".")
    head = parts[0]
    if head == "os" and "urandom" in parts[1:]:
        return Reason.TIME_OR_RANDOM
    if head in _IO_ROOTS or (head == "builtins" and len(parts) > 1 and parts[1] in _BUILTIN_IO):
        return Reason.IO_STATIC
    if d == "date.today":
        return Reason.TIME_OR_RANDOM
    if (
        head in _TIME_ROOTS
        or (head == "datetime" and parts[-1] in _TIME_ATTRS)
        or d == "sys.stdout"
        or d.startswith("sys.stdout.")
        or d == "sys.stderr"
        or d.startswith("sys.stderr.")
    ):
        return Reason.TIME_OR_RANDOM if head in _TIME_ROOTS or head == "datetime" else Reason.IO_STATIC
    return None


def _seeded_random(call: ast.Call) -> bool:
    values = [*call.args, *(kw.value for kw in call.keywords)]
    return bool(values) and all(_const_seed(v) for v in values)


def _const_seed(v: ast.AST) -> bool:
    if isinstance(v, ast.Constant):
        return v.value is not None
    if isinstance(v, ast.UnaryOp) and isinstance(v.op, (ast.UAdd, ast.USub)):
        return isinstance(v.operand, ast.Constant) and isinstance(
            v.operand.value, (int, float)
        )
    return False


def _getattr_reason(call: ast.Call, scope: _Scope) -> Reason | None:
    args = call.args
    if len(args) < 2:
        return None
    base, attr = _unwrap(args[0]), args[1]
    d, tag = _root_dotted(base, scope)
    base_reason = _expr_reason(base, scope)
    if isinstance(attr, ast.Constant) and isinstance(attr.value, str):
        if tag == "io":
            return Reason.IO_STATIC
        if tag == "time":
            return Reason.TIME_OR_RANDOM
        if d:
            return _classify_dotted(f"{d}.{attr.value}")
        return base_reason
    if tag == "io":
        return Reason.IO_STATIC
    if tag == "time":
        return Reason.TIME_OR_RANDOM
    if base_reason is not None:
        return base_reason
    if d:
        return _classify_dotted(d)
    return None


def _call_reason(call: ast.Call, scope: _Scope) -> Reason | None:
    """The purity reason a call node implies, or None."""
    f = _unwrap(call.func)
    if isinstance(f, ast.Name):
        _, kind, val = _lookup(scope, f.id)
        if kind == "io":
            return Reason.IO_STATIC
        if kind == "time":
            return Reason.TIME_OR_RANDOM
        if kind == "local":
            return None
        d = val if kind == "binding" else f.id
        if f.id == "getattr" and (kind == "none" or d == "builtins.getattr"):
            return _getattr_reason(call, scope)
        if d == "random.Random":
            return None if _seeded_random(call) else Reason.TIME_OR_RANDOM
        r = _classify_dotted(d)
        if r is not None:
            return r
        if kind == "none" and f.id in _BUILTIN_IO:
            return Reason.IO_STATIC
        return None
    if isinstance(f, ast.Attribute):
        d, tag = _root_dotted(f, scope)
        if tag == "io":
            return Reason.IO_STATIC
        if tag == "time":
            return Reason.TIME_OR_RANDOM
        if tag == "other":
            return _expr_reason(f.value, scope)
        if d is None:
            return None
        if d == "builtins.getattr":
            return _getattr_reason(call, scope)
        if d == "random.Random":
            return None if _seeded_random(call) else Reason.TIME_OR_RANDOM
        return _classify_dotted(d)
    return _expr_reason(f, scope)


def _expr_reason(expr: ast.AST, scope: _Scope) -> Reason | None:
    """The purity reason implied by evaluating expr (call result or reference)."""
    expr = _unwrap(expr)
    if isinstance(expr, ast.Call):
        return _call_reason(expr, scope)
    if isinstance(expr, ast.Attribute):
        d, tag = _root_dotted(expr, scope)
        if tag == "io":
            return Reason.IO_STATIC
        if tag == "time":
            return Reason.TIME_OR_RANDOM
        if tag == "other":
            return _expr_reason(expr.value, scope)
        if d is None:
            return None
        return _classify_dotted(d)
    if isinstance(expr, ast.Name):
        _, kind, val = _lookup(scope, expr.id)
        if kind == "io":
            return Reason.IO_STATIC
        if kind == "time":
            return Reason.TIME_OR_RANDOM
        if kind == "binding" and val is not None:
            return _classify_dotted(val)
        if kind == "none" and expr.id in _BUILTIN_IO:
            return Reason.IO_STATIC
        return None
    if isinstance(expr, (ast.Constant, ast.Lambda, *_COMP_TYPES)):
        return None
    for child in ast.iter_child_nodes(expr):
        if isinstance(child, ast.expr):
            r = _expr_reason(child, scope)
            if r is not None:
                return r
    return None


def _uname(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:
        return type(node).__name__


def _is_local_binding(name: str, scope: _Scope) -> bool:
    s: _Scope | None = scope
    while s is not None:
        if not s.is_module and (
            name in s.locals_
            or name in s.bindings
            or name in s.io_names
            or name in s.time_names
        ):
            return True
        s = s.parent
    return False


def _check_store(
    t: ast.AST,
    scope: _Scope,
    side: str,
    line: int,
    flags: set[PurityFlag],
    self_ok: bool,
    delete: bool = False,
) -> None:
    if isinstance(t, (ast.Tuple, ast.List)):
        for e in t.elts:
            _check_store(e, scope, side, line, flags, self_ok, delete)
        return
    if isinstance(t, ast.Starred):
        _check_store(t.value, scope, side, line, flags, self_ok, delete)
        return
    if isinstance(t, ast.Name):
        if delete and not _is_local_binding(t.id, scope):
            flags.add(
                _flag(Reason.GLOBAL_STATE, side, line, f"writes {_uname(t)}")
            )
        return
    if isinstance(t, (ast.Attribute, ast.Subscript)):
        _check_root(t, scope, side, line, flags, self_ok)


def _check_root(
    t: ast.AST,
    scope: _Scope,
    side: str,
    line: int,
    flags: set[PurityFlag],
    self_ok: bool,
) -> None:
    root = t
    while isinstance(root, (ast.Attribute, ast.Subscript, ast.Starred)):
        root = root.value
    if not isinstance(root, ast.Name):
        return
    if root.id == "self":
        if self_ok:
            flags.add(
                _flag(Reason.GLOBAL_STATE, side, line, f"writes {_uname(t)}")
            )
        return
    sc, kind, _ = _lookup(scope, root.id)
    if kind in ("io", "time"):
        return
    if kind == "local" and sc is not None and not sc.is_module:
        return
    flags.add(
        _flag(Reason.GLOBAL_STATE, side, line, f"writes {_uname(t)}")
    )


def _flag(code: Reason, side: str, line: int, detail: str) -> PurityFlag:
    return PurityFlag(code=code, side=side, line=line, detail=detail)  # type: ignore[arg-type]


def _defaults(args: ast.arguments) -> list[ast.AST]:
    return list(args.defaults) + [k for k in args.kw_defaults if k is not None]


def _arg_annotations(args: ast.arguments) -> list[ast.AST]:
    out = []
    for a in (
        *getattr(args, "posonlyargs", ()),
        *args.args,
        *args.kwonlyargs,
    ):
        if a.annotation is not None:
            out.append(a.annotation)
    for a in (args.vararg, args.kwarg):
        if a is not None and a.annotation is not None:
            out.append(a.annotation)
    return out


def _check(
    n: ast.AST,
    scope: _Scope,
    side: str,
    line: int,
    flags: set[PurityFlag],
    call_attrs: set[int],
    self_ok: bool,
) -> None:
    if isinstance(n, ast.Call):
        r = _call_reason(n, scope)
        if r is not None:
            flags.add(_flag(r, side, line, f"calls {_uname(n.func)}"))
    elif isinstance(n, ast.Attribute):
        if id(n) in call_attrs:
            return
        r = _expr_reason(n, scope)
        if r is not None:
            flags.add(_flag(r, side, line, f"uses {_uname(n)}"))
    elif isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        targets = n.targets if isinstance(n, ast.Assign) else [n.target]
        for t in targets:
            _check_store(t, scope, side, line, flags, self_ok)
    elif isinstance(n, ast.Delete):
        for t in n.targets:
            _check_store(t, scope, side, line, flags, self_ok, delete=True)
    elif isinstance(n, (ast.For, ast.AsyncFor)):
        _check_store(n.target, scope, side, line, flags, self_ok)
    elif isinstance(n, (ast.With, ast.AsyncWith)):
        for item in n.items:
            if item.optional_vars is not None:
                _check_store(item.optional_vars, scope, side, line, flags, self_ok)
    elif isinstance(n, ast.Global):
        flags.add(_flag(Reason.GLOBAL_STATE, side, line, "global statement"))
    elif isinstance(n, ast.Nonlocal):
        flags.add(_flag(Reason.GLOBAL_STATE, side, line, "nonlocal statement"))


def _visit(
    n: ast.AST,
    scope: _Scope,
    offset: int,
    side: str,
    flags: set[PurityFlag],
    call_attrs: set[int],
    self_ok: bool,
) -> None:
    if hasattr(n, "lineno"):
        _check(n, scope, side, offset + n.lineno, flags, call_attrs, self_ok)
    if isinstance(n, ast.Lambda):
        for d in _defaults(n.args):
            _visit(d, scope, offset, side, flags, call_attrs, self_ok)
        _visit(
            n.body, _build_scope(n, scope), offset, side, flags, call_attrs, self_ok
        )
        return
    if isinstance(n, _FUNC_TYPES):
        for d in n.decorator_list:
            _visit(d, scope, offset, side, flags, call_attrs, self_ok)
        for d in _defaults(n.args) + _arg_annotations(n.args):
            _visit(d, scope, offset, side, flags, call_attrs, self_ok)
        if n.returns is not None:
            _visit(n.returns, scope, offset, side, flags, call_attrs, self_ok)
        child = _build_scope(n, scope)
        for s in n.body:
            _visit(s, child, offset, side, flags, call_attrs, self_ok)
        return
    if isinstance(n, ast.ClassDef):
        for d in n.decorator_list:
            _visit(d, scope, offset, side, flags, call_attrs, self_ok)
        for b in n.bases:
            _visit(b, scope, offset, side, flags, call_attrs, self_ok)
        for k in n.keywords:
            _visit(k.value, scope, offset, side, flags, call_attrs, self_ok)
        child = _build_scope(n, scope)
        for s in n.body:
            _visit(s, child, offset, side, flags, call_attrs, False)
        return
    if isinstance(n, _COMP_TYPES):
        gens = n.generators
        _visit(gens[0].iter, scope, offset, side, flags, call_attrs, self_ok)
        comp_scope = _build_comp_scope(n, scope)
        for i, gen in enumerate(gens):
            if i > 0:
                _visit(gen.iter, comp_scope, offset, side, flags, call_attrs, self_ok)
            _visit(gen.target, comp_scope, offset, side, flags, call_attrs, self_ok)
            _check_store(
                gen.target,
                comp_scope,
                side,
                offset + gen.target.lineno,
                flags,
                self_ok,
            )
            for cond in gen.ifs:
                _visit(cond, comp_scope, offset, side, flags, call_attrs, self_ok)
        if isinstance(n, ast.DictComp):
            _visit(n.key, comp_scope, offset, side, flags, call_attrs, self_ok)
            _visit(n.value, comp_scope, offset, side, flags, call_attrs, self_ok)
        else:
            _visit(n.elt, comp_scope, offset, side, flags, call_attrs, self_ok)
        return
    for c in ast.iter_child_nodes(n):
        _visit(c, scope, offset, side, flags, call_attrs, self_ok)


def _func_attr_chain(func: ast.AST) -> list[ast.Attribute]:
    chain: list[ast.Attribute] = []
    expr = _unwrap(func)
    while isinstance(expr, ast.Attribute):
        chain.append(expr)
        expr = _unwrap(expr.value)
    return chain


def _scan_root(
    root: ast.AST,
    scope: _Scope,
    offset: int,
    side: str,
    flags: set[PurityFlag],
    self_ok: bool,
) -> None:
    call_attrs: set[int] = set()
    for n in ast.walk(root):
        if isinstance(n, ast.Call):
            for a in _func_attr_chain(n.func):
                call_attrs.add(id(a))
    _visit(root, scope, offset, side, flags, call_attrs, self_ok)


def _is_overload(n: ast.AST) -> bool:
    for d in getattr(n, "decorator_list", []):
        target = d.func if isinstance(d, ast.Call) else d
        if isinstance(target, ast.Name) and target.id == "overload":
            return True
        if isinstance(target, ast.Attribute) and target.attr == "overload":
            return True
    return False


def _find(body: list[ast.stmt], parts: list[str]) -> ast.AST | None:
    """Last non-@overload def matching parts; falls back to last match."""
    last: ast.AST | None = None
    last_real: ast.AST | None = None
    for n in body:
        if isinstance(n, _FUNC_TYPES) and n.name == parts[0] and len(parts) == 1:
            last = n
            if not _is_overload(n):
                last_real = n
        elif isinstance(n, ast.ClassDef) and n.name == parts[0] and len(parts) > 1:
            found = _find(n.body, parts[1:])
            if found is not None:
                last = found
                last_real = found
    return last_real or last


def _first_func(tree: ast.Module) -> ast.AST | None:
    return next((n for n in tree.body if isinstance(n, _FUNC_TYPES)), None)


def _load_side(
    module_src: str | None,
    func_src: str | None,
    qualname: str,
    span: Span | None,
) -> tuple[ast.Module, ast.AST, int, dict[str, ast.AST]] | None:
    """Resolve the function node, line offset, and same-module function table."""
    if module_src is not None:
        try:
            tree = ast.parse(module_src)
        except (SyntaxError, ValueError):
            tree = None
        if tree is not None:
            node = _find(tree.body, qualname.split("."))
            if node is not None:
                table = {
                    n.name: n
                    for n in tree.body
                    if isinstance(n, _FUNC_TYPES) and not _is_overload(n)
                }
                return tree, node, 0, table
    if not func_src:
        return None
    try:
        tree = ast.parse(func_src)
    except (SyntaxError, ValueError):
        return None
    parts = qualname.split(".")
    node = (
        _find(tree.body, parts)
        or _find(tree.body, [parts[-1]])
        or _first_func(tree)
    )
    if node is None:
        return None
    offset = span.start - 1 if span is not None else 0
    return tree, node, offset, {}


def _scan_side(
    module_src: str | None,
    func_src: str | None,
    qualname: str,
    span: Span | None,
    side: str,
) -> list[PurityFlag]:
    loaded = _load_side(module_src, func_src, qualname, span)
    if loaded is None:
        return []
    tree, target, offset, table = loaded
    module_scope = _build_scope(tree, None, is_module=True)
    flags: set[PurityFlag] = set()
    called = {
        n.func.id
        for n in ast.walk(target)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    # _visit builds each def's own scope for its body. Decorators, defaults and annotations are
    # evaluated in the enclosing scope, so the roots start from the module scope.
    roots = [target] + [
        table[name] for name in sorted(called) if name in table and table[name] is not target
    ]
    method_under_test = "." in qualname
    for root in roots:
        _scan_root(
            root,
            module_scope,
            offset,
            flags=flags,
            side=side,
            self_ok=method_under_test and root is target,
        )
    return list(flags)


_REASON_ORDER = (Reason.IO_STATIC, Reason.TIME_OR_RANDOM, Reason.GLOBAL_STATE)


def static_scan(
    pair: FunctionPair,
    override: bool = False,
    *,
    old_module_src: str | None = None,
    new_module_src: str | None = None,
) -> PurityReport:
    flags: list[PurityFlag] = []
    if pair.old_src is not None or old_module_src is not None:
        flags += _scan_side(
            old_module_src, pair.old_src, pair.qualname, pair.old_span, "old"
        )
    if pair.new_src is not None or new_module_src is not None:
        flags += _scan_side(
            new_module_src, pair.new_src, pair.qualname, pair.new_span, "new"
        )
    ordered = sorted(
        set(flags),
        key=lambda f: (_REASON_ORDER.index(f.code), f.side, f.line, f.detail),
    )
    return PurityReport(
        static_flags=tuple(ordered),
        pure=override or not ordered,
        override=override,
    )


def first_reason(report: PurityReport) -> Reason | None:
    if report.pure:
        return None
    for code in _REASON_ORDER:
        if any(f.code == code for f in report.static_flags):
            return code
    return None

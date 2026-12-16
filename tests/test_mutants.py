import ast
import difflib
import textwrap

from tools.mutants import OPERATORS, Mutant, generate


def _gen(src, fn="f"):
    return generate(textwrap.dedent(src), fn)


def _by_op(src, operator, fn="f"):
    return [m for m in _gen(src, fn) if m.operator == operator]


def _single_site_changes(original_src, mutants):
    """Each mutant differs from the original in exactly one diff region."""
    original = ast.unparse(ast.parse(textwrap.dedent(original_src)))
    for mutant in mutants:
        opcodes = [
            op
            for op in difflib.SequenceMatcher(None, original.splitlines(), mutant.source.splitlines()).get_opcodes()
            if op[0] != "equal"
        ]
        assert len(opcodes) == 1, (mutant.operator, mutant.site, opcodes)


BOUNDARY_SRC = """
def f(a, b, c, d):
    if a < b:
        return c <= d
    if a > b:
        return c >= d
    return a == b

def other(x, y):
    return x < y
"""


def test_boundary_flip():
    mutants = _by_op(BOUNDARY_SRC, "boundary_flip")
    assert len(mutants) == 4
    assert [m.site for m in mutants] == [0, 1, 2, 3]
    sources = [m.source for m in mutants]
    assert any("a <= b" in s for s in sources)
    assert any("c < d" in s for s in sources)
    assert any("a >= b" in s for s in sources)
    assert any("c > d" in s for s in sources)
    assert all("x <= y" not in s for s in sources)
    _single_site_changes(BOUNDARY_SRC, mutants)


def test_boundary_flip_chained_comparison():
    src = """
    def f(a, b, c):
        return a < b < c
    """
    mutants = _by_op(src, "boundary_flip")
    assert len(mutants) == 2
    assert [m.site for m in mutants] == [0, 1]
    assert "a <= b < c" in mutants[0].source
    assert "a < b <= c" in mutants[1].source
    _single_site_changes(src, mutants)


DROP_SRC = """
def f(x, items):
    if x is None:
        return 0
    if not x:
        raise ValueError("empty")
    if len(items) == 0:
        return []
    return x
"""


def test_drop_none_guard():
    mutants = _by_op(DROP_SRC, "drop_none_guard")
    assert len(mutants) == 3
    assert "if x is None" not in mutants[0].source
    assert "if not x" in mutants[0].source
    assert "if not x" not in mutants[1].source
    assert "if len(items) == 0" not in mutants[2].source
    _single_site_changes(DROP_SRC, mutants)


def test_drop_none_guard_leaves_pass():
    src = """
    def f(x):
        if x is None:
            return 0
    """
    mutants = _by_op(src, "drop_none_guard")
    assert len(mutants) == 1
    assert "pass" in mutants[0].source
    compile(mutants[0].source, "<mutant>", "exec")


def test_drop_none_guard_is_not_none():
    src = """
    def f(x):
        if x is not None:
            return x
        return 0
    """
    mutants = _by_op(src, "drop_none_guard")
    assert len(mutants) == 1
    assert "is not None" not in mutants[0].source


def test_drop_none_guard_skips_if_else():
    src = """
    def f(x):
        if x is None:
            return 0
        else:
            return x
    """
    assert _by_op(src, "drop_none_guard") == []


def test_drop_none_guard_elif_no_pass():
    src = """
    def f(x, y):
        if x:
            return 1
        elif y is None:
            return 0
    """
    mutants = _by_op(src, "drop_none_guard")
    assert len(mutants) == 1
    # removing the elif branch should not leave `else: pass`
    assert "else" not in mutants[0].source
    assert "pass" not in mutants[0].source
    compile(mutants[0].source, "<mutant>", "exec")


EXC_CASES = [
    ("ValueError", "TypeError"),
    ("TypeError", "ValueError"),
    ("KeyError", "IndexError"),
    ("IndexError", "KeyError"),
    ("RuntimeError", "ValueError"),
    ("OSError", "RuntimeError"),
]


def test_exc_type_swap():
    for original, expected in EXC_CASES:
        src = f"def f():\n    raise {original}('x')\n"
        mutants = _by_op(src, "exc_type_swap")
        assert len(mutants) == 1, original
        assert f"raise {expected}(" in mutants[0].source, original


def test_exc_type_swap_bare_raise_not_mutated():
    src = """
    def f():
        try:
            boom()
        except ValueError:
            raise
    """
    # bare `raise` has no exc name to swap; the handler itself is not a Raise of a name
    assert _by_op(src, "exc_type_swap") == []


def test_exc_type_swap_bare_raise_valueerror():
    src = """
    def f():
        raise ValueError
    """
    mutants = _by_op(src, "exc_type_swap")
    assert len(mutants) == 1
    assert "raise TypeError" in mutants[0].source


SORTED_SRC = """
def f(items):
    a = sorted(items)
    b = sorted(items, reverse=True)
    c = sorted(items, key=len)
    d = sorted(items, key=len, reverse=True)
    items.sort()
    items.sort(reverse=False)
    items.sort(key=str)
    return a, b, c, d
"""


def test_sorted_key_swap():
    mutants = _by_op(SORTED_SRC, "sorted_key_swap")
    assert len(mutants) == 7
    assert mutants[0].source.count("reverse=True") == 3
    assert mutants[1].source.count("reverse=False") == 2
    assert mutants[2].source.count("key=len") == 1
    assert mutants[3].source.count("key=len") == 1
    assert mutants[3].source.count("reverse=True") == 2
    assert mutants[4].source.count("items.sort(reverse=True)") == 1
    assert mutants[5].source.count("items.sort(reverse=True)") == 1
    assert "reverse=False" not in mutants[5].source
    assert "key=str" not in mutants[6].source
    assert mutants[6].source.count("items.sort(reverse=True)") == 0
    _single_site_changes(SORTED_SRC, mutants)


def test_sorted_key_swap_non_constant_reverse():
    src = """
    def f(items, flag):
        return sorted(items, reverse=flag)
    """
    # non-constant reverse: no flip, and reverse kwarg already exists so no add
    assert _by_op(src, "sorted_key_swap") == []


DIV_SRC = """
def f(a, b, c, d):
    q = a // b
    r = c / d
    q //= 2
    r /= 2
    return q, r
"""


def test_int_float_div():
    mutants = _by_op(DIV_SRC, "int_float_div")
    assert len(mutants) == 4
    sources = [m.source for m in mutants]
    assert any("a / b" in s for s in sources)
    assert any("c // d" in s for s in sources)
    assert any("q /= 2" in s for s in sources)
    assert any("r //= 2" in s for s in sources)
    _single_site_changes(DIV_SRC, mutants)


REORDER_SRC = """
def f(x):
    if x < 0:
        return "neg"
    if x == 0:
        return "zero"
    if x > 0:
        return "pos"
    return "other"
"""


def test_early_return_reorder():
    mutants = _by_op(REORDER_SRC, "early_return_reorder")
    assert len(mutants) == 2
    assert mutants[0].source.index("'zero'") < mutants[0].source.index("'neg'")
    assert mutants[1].source.index("'pos'") < mutants[1].source.index("'zero'")


def test_early_return_reorder_skips_if_else():
    src = """
    def f(x):
        if x < 0:
            return "neg"
        else:
            return "other"
        if x > 0:
            return "pos"
    """
    # first if has orelse so it's not a return-if; no adjacent return-if pair
    assert _by_op(src, "early_return_reorder") == []


DEFAULT_SRC = """
def f(a, b=1, c=1.5, d="hi", e=True, g=None, h=-1):
    return a
"""


def test_default_arg_change():
    mutants = _by_op(DEFAULT_SRC, "default_arg_change")
    assert len(mutants) == 5
    sources = [m.source for m in mutants]
    assert any("b=2" in s for s in sources)
    assert any("c=2.5" in s for s in sources)
    assert any("d='hix'" in s for s in sources)
    assert any("e=False" in s for s in sources)
    assert any("g=0" in s for s in sources)
    _single_site_changes(DEFAULT_SRC, mutants)


def test_default_arg_change_empty_string():
    src = """
    def f(s=""):
        return s
    """
    mutants = _by_op(src, "default_arg_change")
    assert len(mutants) == 1
    assert "s='x'" in mutants[0].source


def test_default_arg_change_kwonly_with_none():
    src = """
    def f(*, a, b=1, c=None):
        return a, b, c
    """
    mutants = _by_op(src, "default_arg_change")
    # a has no default, b=1 -> 2, c=None -> 0
    assert len(mutants) == 2
    assert any("b=2" in m.source for m in mutants)
    assert any("c=0" in m.source for m in mutants)
    # must not touch a (no default) and must not crash on None in kw_defaults list
    assert all("a=" not in m.source.split("def f(")[1].split(")")[0] for m in mutants)


STRIP_SRC = """
def f(s):
    a = s.strip()
    b = s.rstrip()
    c = s.lstrip()
    d = s.lower()
    e = s.casefold()
    return a, b, c, d, e
"""


def test_strip_variant():
    mutants = _by_op(STRIP_SRC, "strip_variant")
    assert len(mutants) == 5
    assert mutants[0].source.count(".rstrip()") == 2
    assert ".strip()" not in mutants[0].source
    assert mutants[1].source.count(".lstrip()") == 2
    assert ".rstrip()" not in mutants[1].source
    assert mutants[2].source.count(".strip()") == 2
    assert ".lstrip()" not in mutants[2].source
    assert mutants[3].source.count(".casefold()") == 2
    assert ".lower()" not in mutants[3].source
    assert mutants[4].source.count(".lower()") == 2
    assert ".casefold()" not in mutants[4].source
    _single_site_changes(STRIP_SRC, mutants)


CLASS_SRC = """
class C:
    def m(self, x):
        if x < 0:
            return 0
        return x
"""


def test_class_method_lookup():
    mutants = _by_op(CLASS_SRC, "boundary_flip", fn="C.m")
    assert len(mutants) == 1
    assert "x <= 0" in mutants[0].source


def test_no_patterns_returns_empty():
    src = """
    def f(x):
        return x + 1
    """
    assert _gen(src) == []


ALL_SRC = """
def f(a, b, items, s, n=1):
    if a < b:
        return 0
    if items is None:
        return 1
    if n == 2:
        raise ValueError("bad")
    ordered = sorted(items, key=len)
    q = a // b
    if s:
        return q
    if a:
        return 1
    s = s.strip()
    return ordered, q, s
"""


def test_all_sources_compile_and_differ():
    src = textwrap.dedent(ALL_SRC)
    base = ast.dump(ast.parse(src))
    mutants = generate(src, "f")
    assert len(mutants) == 9
    for mutant in mutants:
        compile(mutant.source, "<mutant>", "exec")
        assert ast.dump(ast.parse(mutant.source)) != base
        assert mutant.operator in OPERATORS
        assert mutant.line >= 1


def test_generate_is_deterministic():
    src = textwrap.dedent(ALL_SRC)
    first = generate(src, "f")
    second = generate(src, "f")
    assert first == second
    assert all(isinstance(m, Mutant) for m in first)


ISOLATION_SRC = """
def f(x, y):
    if x < y:
        return x
    return y

def g(x, y):
    if x < y:
        return x
    return y
"""


def test_other_function_untouched():
    src = textwrap.dedent(ISOLATION_SRC)
    original = ast.parse(src)
    g_before = next(n for n in original.body if isinstance(n, ast.FunctionDef) and n.name == "g")
    mutants = generate(src, "f")
    assert mutants
    for mutant in mutants:
        tree = ast.parse(mutant.source)
        g_after = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "g")
        assert ast.dump(g_after) == ast.dump(g_before)


NESTED_INNER_SRC = """
def outer(x):
    def inner(items, n=1, flag=True):
        if n < 0:
            return 0
        if items is None:
            return []
        if not items:
            raise ValueError("empty")
        s = sorted(items, key=len)
        q = n // 2
        n //= 3
        if flag:
            return s
        if n > 0:
            return q
        t = " hi ".strip()
        return t
    return inner(x)
"""


def test_nested_inner_function_not_mutated():
    # outer has no patterns of its own; inner has every operator pattern
    assert _gen(NESTED_INNER_SRC, "outer") == []


NESTED_CLASS_SRC = """
def outer(x):
    class Inner:
        def m(self, v=1):
            if v < 0:
                return 0
            if self is None:
                return 1
            raise ValueError("x")
    return Inner()
"""


def test_nested_class_method_not_mutated():
    assert _gen(NESTED_CLASS_SRC, "outer") == []


DECORATOR_DEFAULT_SRC = """
def dec(*a, **k):
    def wrap(fn):
        return fn
    return wrap

@dec(1 < 2, 4 // 2)
def f(x: int = 10 // 2):
    return x
"""


def test_decorator_and_default_expr_not_mutated_by_body_operators():
    mutants = _gen(DECORATOR_DEFAULT_SRC, "f")
    # No body operators should fire. The default is a BinOp (not a Constant), so
    # default_arg_change also should not apply.
    assert mutants == []


def test_reorder_does_not_enter_nested_function():
    src = """
    def outer(x):
        def inner(y):
            if y < 0:
                return "neg"
            if y == 0:
                return "zero"
            return y
        return inner(x)
    """
    assert _by_op(src, "early_return_reorder", "outer") == []


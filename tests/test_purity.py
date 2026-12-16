"""Tests for seam_diff.purity."""
from __future__ import annotations

from seam_diff.model import FunctionPair, PurityReport, Reason, Span
from seam_diff.purity import first_reason, static_scan


def make_pair(
    old: str | None,
    new: str | None,
    *,
    qualname: str = "f",
    path: str = "m.py",
    old_module: str | None = None,
    new_module: str | None = None,
) -> FunctionPair:
    def span_of(src: str | None) -> Span | None:
        if src is None:
            return None
        return Span(start=1, end=src.count("\n") + 1)

    return FunctionPair(
        id=f"{path}::{qualname}",
        path=path,
        old_path=None,
        qualname=qualname,
        old_src=old,
        new_src=new,
        old_span=span_of(old),
        new_span=span_of(new),
        status="modified",
        signature_compat="same",
        callable_kind="function",
        complexity=1,
    )


def scan(old: str | None, new: str | None, **kw) -> PurityReport:
    pair = make_pair(old, new, **{k: v for k, v in kw.items() if k in {"qualname", "path"}})
    module_old = kw.get("old_module")
    module_new = kw.get("new_module")
    return static_scan(
        pair,
        old_module_src=module_old,
        new_module_src=module_new,
    )


def codes(report: PurityReport) -> set[Reason]:
    return {f.code for f in report.static_flags}


def test_io_static_flags() -> None:
    src = (
        "import os\n"
        "import subprocess\n"
        "from pathlib import Path\n"
        "def f(p):\n"
        "    open(p).read()\n"
        "    print('x')\n"
        "    os.path.exists(p)\n"
        "    subprocess.run(['ls'])\n"
        "    Path(p).write_text('y')\n"
    )
    report = scan(src, src)
    assert Reason.IO_STATIC in codes(report)
    assert not report.pure
    assert first_reason(report) == Reason.IO_STATIC
    assert all(f.side == "new" or f.side == "old" for f in report.static_flags)


def test_time_or_random_flags() -> None:
    src = (
        "import time\n"
        "import random\n"
        "import uuid\n"
        "from datetime import datetime\n"
        "def f():\n"
        "    time.time()\n"
        "    datetime.now()\n"
        "    random.random()\n"
        "    uuid.uuid4()\n"
    )
    report = scan(src, src)
    assert Reason.TIME_OR_RANDOM in codes(report)
    assert Reason.IO_STATIC not in codes(report)
    assert first_reason(report) == Reason.TIME_OR_RANDOM


def test_seeded_random_not_flagged() -> None:
    src = (
        "import random\n"
        "def f():\n"
        "    rng = random.Random(42)\n"
        "    return rng.random()\n"
    )
    report = scan(src, src)
    assert report.static_flags == ()
    assert report.pure


def test_unseeded_random_flagged() -> None:
    src = "import random\ndef f():\n    return random.random()\n"
    report = scan(src, src)
    assert Reason.TIME_OR_RANDOM in codes(report)


def test_global_state_flags() -> None:
    src = (
        "CONFIG = {}\n"
        "def f():\n"
        "    global COUNT\n"
        "    COUNT = 1\n"
        "    CONFIG['k'] = 2\n"
        "    return CONFIG\n"
    )
    report = scan(src, src)
    assert Reason.GLOBAL_STATE in codes(report)
    details = [f.detail for f in report.static_flags if f.code == Reason.GLOBAL_STATE]
    assert any("global statement" in d for d in details)
    assert any("CONFIG" in d for d in details)


def test_self_attribute_assignment_flagged() -> None:
    module = (
        "class C:\n"
        "    def m(self):\n"
        "        self.x = 1\n"
        "        return self.x\n"
    )
    pair = make_pair(module, module, qualname="C.m")
    report = static_scan(
        pair, old_module_src=module, new_module_src=module
    )
    assert Reason.GLOBAL_STATE in codes(report)


def test_helper_called_by_bare_name_flagged_one_level() -> None:
    module = (
        "def load():\n"
        "    return open('f.txt').read()\n"
        "\n"
        "def f():\n"
        "    return load()\n"
    )
    pair = make_pair(module, module)
    report = static_scan(pair, old_module_src=module, new_module_src=module)
    io_flags = [f for f in report.static_flags if f.code == Reason.IO_STATIC]
    assert io_flags
    # helper's open() sits on module line 2
    assert any(f.line == 2 for f in io_flags)


def test_pure_function_has_no_flags() -> None:
    src = (
        "import math\n"
        "def f(xs):\n"
        "    total = sum(x * x for x in xs)\n"
        "    return sorted(xs, key=lambda x: -abs(x)) + [math.floor(total)]\n"
    )
    report = scan(src, src)
    assert report.static_flags == ()
    assert report.pure
    assert first_reason(report) is None


def test_override_keeps_flags_but_pure() -> None:
    src = "def f():\n    return open('x').read()\n"
    pair = make_pair(src, src)
    report = static_scan(pair, override=True)
    assert report.static_flags
    assert report.pure
    assert report.override
    assert first_reason(report) is None


def test_first_reason_order_prefers_io() -> None:
    src = (
        "import time\n"
        "def f():\n"
        "    time.time()\n"
        "    open('x')\n"
    )
    report = scan(src, src)
    assert first_reason(report) == Reason.IO_STATIC


def test_local_subscript_not_flagged() -> None:
    src = "def f():\n    d = {}\n    d['k'] = 1\n    return d\n"
    report = scan(src, src)
    assert Reason.GLOBAL_STATE not in codes(report)


def test_io_static_per_api() -> None:
    calls = [
        "open('x')",
        "print(1)",
        "input()",
        "exec('x=1')",
        "eval('1')",
        "compile('1', '', 'exec')",
        "__import__('os')",
    ]
    for call in calls:
        src = f"def f():\n    return {call}\n"
        report = scan(src, src)
        assert Reason.IO_STATIC in codes(report), call


def test_io_static_import_aliases() -> None:
    cases = [
        ("from os import remove\ndef f(p):\n    remove(p)\n", Reason.IO_STATIC),
        ("import os as o\ndef f(p):\n    o.remove(p)\n", Reason.IO_STATIC),
        ("import os\ndef f(p):\n    o = os\n    o.remove(p)\n", Reason.IO_STATIC),
        ("import io\ndef f():\n    return io.open('x')\n", Reason.IO_STATIC),
        ("import builtins\ndef f():\n    return builtins.open('x')\n", Reason.IO_STATIC),
        ("from io import open as io_open\ndef f():\n    return io_open('x')\n", Reason.IO_STATIC),
        ("from pathlib import Path as P\ndef f(x):\n    return P(x).read_text()\n", Reason.IO_STATIC),
        ("import pathlib\ndef f(x):\n    return pathlib.Path(x).write_text('y')\n", Reason.IO_STATIC),
    ]
    for src, want in cases:
        report = scan(src, src)
        assert want in codes(report), src


def test_path_instance_methods_flagged() -> None:
    src = (
        "from pathlib import Path\n"
        "def f(x):\n"
        "    p = Path(x)\n"
        "    p.write_text('y')\n"
        "    return p\n"
    )
    report = scan(src, src)
    assert Reason.IO_STATIC in codes(report)


def test_time_aliases() -> None:
    cases = [
        "from time import time\ndef f():\n    return time()\n",
        "import time as t\ndef f():\n    return t.time()\n",
        "from random import randint\ndef f():\n    return randint(1, 5)\n",
        "from datetime import datetime as dt\ndef f():\n    return dt.now()\n",
        "import datetime\ndef f():\n    return datetime.datetime.utcnow()\n",
    ]
    for src in cases:
        report = scan(src, src)
        assert Reason.TIME_OR_RANDOM in codes(report), src
        assert Reason.IO_STATIC not in codes(report), src


def test_getattr_on_flagged_module() -> None:
    src = (
        "import os\n"
        "def f(name):\n"
        "    return getattr(os, 'remove')('x')\n"
    )
    report = scan(src, src)
    assert Reason.IO_STATIC in codes(report)
    src2 = "import os\ndef f(name):\n    return getattr(os, name)\n"
    report2 = scan(src2, src2)
    assert Reason.IO_STATIC in codes(report2)


def test_non_call_attribute_references_flagged() -> None:
    src = (
        "import os\n"
        "import time\n"
        "def f(p):\n"
        "    exists = os.path.exists\n"
        "    env = os.environ\n"
        "    clock = time.time\n"
        "    return exists(p)\n"
    )
    report = scan(src, src)
    assert Reason.IO_STATIC in codes(report)
    assert Reason.TIME_OR_RANDOM in codes(report)


def test_shadowed_module_names_not_flagged() -> None:
    src = (
        "import os\n"
        "import time\n"
        "import sys\n"
        "def f(time, os, sys):\n"
        "    time.sleep(1)\n"
        "    os.remove('x')\n"
        "    return sys.argv\n"
    )
    report = scan(src, src)
    assert report.static_flags == ()
    src2 = (
        "def f():\n"
        "    os = fetch()\n"
        "    os.remove('x')\n"
        "    return os\n"
    )
    report2 = scan(src2, src2)
    assert report2.static_flags == ()


def test_local_import_still_flagged() -> None:
    src = "def f(p):\n    import os\n    os.remove(p)\n"
    report = scan(src, src)
    assert Reason.IO_STATIC in codes(report)


def test_os_urandom_only_time_or_random() -> None:
    src = "import os\ndef f():\n    return os.urandom(4)\n"
    report = scan(src, src)
    assert Reason.TIME_OR_RANDOM in codes(report)
    assert Reason.IO_STATIC not in codes(report)
    assert first_reason(report) == Reason.TIME_OR_RANDOM


def test_random_random_none_flagged_negative_not() -> None:
    src_none = "import random\ndef f():\n    return random.Random(None).random()\n"
    assert Reason.TIME_OR_RANDOM in codes(scan(src_none, src_none))
    src_neg = "import random\ndef f():\n    return random.Random(-1).random()\n"
    assert scan(src_neg, src_neg).static_flags == ()
    src_empty = "import random\ndef f():\n    return random.Random().random()\n"
    assert Reason.TIME_OR_RANDOM in codes(scan(src_empty, src_empty))


def test_global_state_targets() -> None:
    src = (
        "CFG = {}\n"
        "def f(v):\n"
        "    (a, b) = v\n"
        "    [c, *rest] = v\n"
        "    CFG['a']['b'] = 1\n"
        "    del CFG['k']\n"
        "    return a\n"
    )
    report = scan(src, src)
    assert Reason.GLOBAL_STATE in codes(report)


def test_global_state_tuple_with_subscript() -> None:
    src = "CFG = {}\ndef f(v):\n    (CFG['x'], y) = v\n    return y\n"
    report = scan(src, src)
    assert Reason.GLOBAL_STATE in codes(report)


def test_nested_function_locals_not_flagged() -> None:
    src = (
        "def f():\n"
        "    def g():\n"
        "        d = {}\n"
        "        d['k'] = 1\n"
        "        del d['k']\n"
        "        return d\n"
        "    return g()\n"
    )
    report = scan(src, src)
    assert Reason.GLOBAL_STATE not in codes(report)


def test_overload_stub_skipped_for_impl() -> None:
    module = (
        "from typing import overload\n"
        "@overload\n"
        "def f(x: int) -> int: ...\n"
        "@overload\n"
        "def f(x: str) -> str: ...\n"
        "def f(x):\n"
        "    return open('x').read()\n"
    )
    pair = make_pair(None, None, qualname="f")
    report = static_scan(pair, old_module_src=module, new_module_src=module)
    io_flags = [f for f in report.static_flags if f.code == Reason.IO_STATIC]
    assert io_flags
    # impl body's open() is on module line 7
    assert any(f.line == 7 for f in io_flags)


def test_old_only_and_new_only_impurity() -> None:
    old_impure = "def f():\n    return open('x').read()\n"
    new_pure = "def f():\n    return 1\n"
    report = static_scan(make_pair(old_impure, new_pure))
    assert {f.side for f in report.static_flags} == {"old"}
    report2 = static_scan(make_pair(new_pure, old_impure))
    assert {f.side for f in report2.static_flags} == {"new"}


def test_function_slice_span_start_offset() -> None:
    from seam_diff.model import FunctionPair

    src = "def f():\n    return open('x').read()\n"
    pair = FunctionPair(
        id="m.py::f",
        path="m.py",
        old_path=None,
        qualname="f",
        old_src=None,
        new_src=src,
        old_span=None,
        new_span=Span(start=5, end=6),
        status="new",
        signature_compat=None,
        callable_kind="function",
        complexity=1,
    )
    report = static_scan(pair)
    io_flags = [f for f in report.static_flags if f.code == Reason.IO_STATIC]
    assert io_flags and all(f.line == 6 for f in io_flags)
    assert all(f.side == "new" for f in io_flags)


def test_module_level_alias_visible_in_function() -> None:
    module = (
        "import os\n"
        "EXISTS = os.path.exists\n"
        "def f(p):\n"
        "    return EXISTS(p)\n"
    )
    pair = make_pair(None, None)
    report = static_scan(pair, old_module_src=module, new_module_src=module)
    assert Reason.IO_STATIC in codes(report)


def _module_scan(src: str) -> set[Reason]:
    return codes(scan(src, src, old_module=src, new_module=src))


def test_parameter_named_like_a_module_does_not_hide_its_own_default():
    assert Reason.IO_STATIC in _module_scan("import os\ndef f(os=os.getcwd()):\n    return os\n")
    assert Reason.TIME_OR_RANDOM in _module_scan("import time\ndef f(*, time=time.time()):\n    return time\n")


def test_alias_chains_resolve_in_source_order():
    assert Reason.IO_STATIC in _module_scan("import os\ndef f():\n    a = os\n    b = a\n    return b.getcwd()\n")
    assert Reason.IO_STATIC in _module_scan("import os\na = os\nb = a\ndef f():\n    return b.getcwd()\n")


def test_builtin_io_through_builtins_module_or_alias():
    assert Reason.IO_STATIC in _module_scan("import builtins\ndef f(s):\n    return builtins.eval(s)\n")
    assert Reason.IO_STATIC in _module_scan("def f():\n    fn = open\n    return fn('x')\n")
    assert _module_scan("def f(print):\n    g = print\n    return g(1)\n") == set()


def test_date_today_without_module_source():
    assert Reason.TIME_OR_RANDOM in codes(scan("def f():\n    return date.today()\n", "def f():\n    return 1\n"))


def test_rebound_alias_keeps_earlier_impure_binding():
    assert Reason.IO_STATIC in _module_scan(
        "import os, math\n"
        "def f():\n"
        "    a = os\n"
        "    r = a.getcwd()\n"
        "    a = math\n"
        "    return r\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "import math\n"
        "def f():\n"
        "    a = open\n"
        "    r = a('x')\n"
        "    a = math\n"
        "    return r\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f(obj):\n"
        "    a = os\n"
        "    r = a.getcwd()\n"
        "    a = obj.attr\n"
        "    return r\n"
    )
    assert Reason.TIME_OR_RANDOM in _module_scan(
        "import math, time\n"
        "def f():\n"
        "    a = time\n"
        "    r = a.time()\n"
        "    a = math\n"
        "    return r\n"
    )
    assert (
        _module_scan(
            "import math\n"
            "def f():\n"
            "    a = math\n"
            "    a = math\n"
            "    return a.floor(1.5)\n"
        )
        == set()
    )


def test_comprehension_targets_do_not_leak_into_enclosing_scope():
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f(xs):\n"
        "    ys = [os for os in xs]\n"
        "    return os.getcwd()\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "def f(xs):\n"
        "    ys = [open for open in xs]\n"
        "    return open('x').read()\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f(xs):\n"
        "    ys = {os for os in xs}\n"
        "    return os.getcwd()\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f(xs):\n"
        "    ys = {k: os for k, os in xs}\n"
        "    return os.getcwd()\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f(xs):\n"
        "    ys = (os for os in xs)\n"
        "    return os.getcwd()\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "def f(xs):\n"
        "    ys = [open(p) for p in xs]\n"
        "    return ys\n"
    )
    assert (
        _module_scan(
            "def f(xs):\n"
            "    ys = [open for open in xs]\n"
            "    return ys\n"
        )
        == set()
    )
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f(xs):\n"
        "    ys = [(p := os) for _ in xs]\n"
        "    return p.getcwd()\n"
    )


def test_imports_in_compound_statements_follow_source_order():
    assert Reason.IO_STATIC in _module_scan(
        "def f(c):\n"
        "    if c:\n"
        "        import math as x\n"
        "        import os as x\n"
        "    return x.getcwd()\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "def f(c):\n"
        "    if c:\n"
        "        import os as x\n"
        "        import math as x\n"
        "    return x.getcwd()\n"
    )
    assert (
        _module_scan(
            "def f(c):\n"
            "    if c:\n"
            "        import math as x\n"
            "        import math as x\n"
            "    return x.floor(1.5)\n"
        )
        == set()
    )


def test_io_instance_name_rebound_to_callable_still_flagged():
    assert Reason.IO_STATIC in _module_scan(
        "from pathlib import Path\n"
        "P = Path('.')\n"
        "P = open\n"
        "def f():\n"
        "    return P('x')\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "GET = getattr(os, 'getcwd')\n"
        "def f():\n"
        "    return GET()\n"
    )
    assert _module_scan(
        "from pathlib import Path\n"
        "P = Path('.')\n"
        "def f(g):\n"
        "    P = g\n"
        "    return P('x')\n"
    ) == set()


def test_comprehension_target_is_visited_and_store_checked():
    assert Reason.IO_STATIC in _module_scan(
        "def f(xs):\n"
        "    d = {}\n"
        "    return [1 for d[open('x').read()] in xs]\n"
    )
    report = scan(
        "G = {}\ndef f(xs):\n    return [1 for G['k'] in xs]\n",
        "G = {}\ndef f(xs):\n    return [1 for G['k'] in xs]\n",
        old_module="G = {}\ndef f(xs):\n    return [1 for G['k'] in xs]\n",
        new_module="G = {}\ndef f(xs):\n    return [1 for G['k'] in xs]\n",
    )
    assert Reason.GLOBAL_STATE in codes(report)
    assert any(f.line == 3 for f in report.static_flags)
    assert _module_scan(
        "def f(xs):\n"
        "    d = {}\n"
        "    return [1 for d['k'] in xs]\n"
    ) == set()
    assert Reason.GLOBAL_STATE in _module_scan(
        "G = {}\n"
        "def f(xs):\n"
        "    for G['k'] in xs:\n"
        "        pass\n"
    )


def test_namedexpr_is_unwrapped_when_resolving_expressions():
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f(xs):\n"
        "    return [(p := os).getcwd() for _ in xs]\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "def f():\n"
        "    return (fn := open)('x')\n"
    )
    assert _module_scan(
        "def f(xs):\n"
        "    return [(p := xs[0]).bit_length() for _ in xs]\n"
    ) == set()


def test_class_scope_does_not_hide_module_names_from_nested_scopes():
    src = (
        "import os\n"
        "def f():\n"
        "    class C:\n"
        "        os = 1\n"
        "        y = [os.getcwd() for _ in range(1)]\n"
        "    return C.y\n"
    )
    assert Reason.IO_STATIC in _module_scan(src)
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f():\n"
        "    class C:\n"
        "        os = 1\n"
        "        def m(self):\n"
        "            return os.getcwd()\n"
        "    return C.m\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f():\n"
        "    class C:\n"
        "        os = 1\n"
        "        g = lambda: os.getcwd()\n"
        "    return C.g\n"
    )
    assert _module_scan(
        "import os\n"
        "def f():\n"
        "    class C:\n"
        "        os = 1\n"
        "        y = [x for x in os]\n"
        "    return C.y\n"
    ) == set()
    assert _module_scan(
        "import os\n"
        "def f():\n"
        "    class C:\n"
        "        os = 1\n"
        "        def m(self, x=os.getcwd()):\n"
        "            return x\n"
        "    return C.m\n"
    ) == set()
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f():\n"
        "    class C:\n"
        "        def m(self, x=os.getcwd()):\n"
        "            return x\n"
        "    return C.m\n"
    )


def test_subscript_and_io_alias_expressions_flagged():
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f():\n"
        "    return os.environ['X'].strip()\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "from pathlib import Path\n"
        "def f():\n"
        "    x = Path\n"
        "    return x('a').read_text()\n"
    )


def test_call_func_chain_does_not_suppress_argument_attributes() -> None:
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f():\n"
        "    return dict(os.environ).get('HOME')\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f():\n"
        "    return str(os.path.sep).strip()\n"
    )
    assert Reason.TIME_OR_RANDOM in _module_scan(
        "import time\n"
        "def f(g):\n"
        "    return g(time.time).strip()\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f():\n"
        "    return dict(os.environ)\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f(g):\n"
        "    return g(os.path)\n"
    )
    assert _module_scan("def f(x):\n    return dict(x).get('HOME')\n") == set()
    assert _module_scan("def f(x):\n    return str(x.sep).strip()\n") == set()


def test_local_class_receiver_and_body_writes_are_local() -> None:
    assert _module_scan(
        "def f(xs):\n"
        "    class Node:\n"
        "        def __init__(self, v): self.v = v\n"
        "    return [Node(x).v for x in xs]\n"
    ) == set()
    assert _module_scan(
        "def f():\n"
        "    class C:\n"
        "        d = {}\n"
        "        d['k'] = 1\n"
        "    return C.d\n"
    ) == set()
    assert Reason.GLOBAL_STATE in _module_scan(
        "CFG = {}\n"
        "def f():\n"
        "    class C:\n"
        "        def m(self):\n"
        "            CFG['k'] = 1\n"
        "    return C\n"
    )
    assert Reason.GLOBAL_STATE in _module_scan(
        "CFG = {}\n"
        "def f():\n"
        "    class C:\n"
        "        CFG['k'] = 1\n"
        "    return C\n"
    )


def test_self_writes_follow_the_method_under_test_not_local_classes() -> None:
    local_class = (
        "class C:\n"
        "    def m(self):\n"
        "        class Node:\n"
        "            def __init__(self, v): self.v = v\n"
        "        return Node(1).v\n"
    )
    assert codes(scan(local_class, local_class, qualname="C.m")) == set()
    closure = (
        "class C:\n"
        "    def m(self):\n"
        "        def g():\n"
        "            self.x = 1\n"
        "        g()\n"
    )
    assert Reason.GLOBAL_STATE in codes(scan(closure, closure, qualname="C.m"))
    slice_src = "def m(self):\n    self.x = 1\n    return self.x\n"
    assert Reason.GLOBAL_STATE in codes(
        scan(slice_src, slice_src, qualname="C.m", old_module=slice_src, new_module=slice_src)
    )
    plain = "def f(self):\n    self.x = 1\n    return self.x\n"
    assert codes(scan(plain, plain)) == set()


def test_time_or_random_call_results_and_their_aliases_are_tracked() -> None:
    assert Reason.TIME_OR_RANDOM in _module_scan(
        "import random\n"
        "RNG = random.Random()\n"
        "def f():\n"
        "    return RNG.random()\n"
    )
    getattr_src = (
        "import time\n"
        "NOW = getattr(time, 'time')\n"
        "def f():\n"
        "    return NOW()\n"
    )
    want = codes(scan(getattr_src, getattr_src, old_module=getattr_src, new_module=getattr_src))
    assert Reason.TIME_OR_RANDOM in want
    assert Reason.IO_STATIC not in want
    assert Reason.TIME_OR_RANDOM in _module_scan(
        "import random\n"
        "RNG = random.Random(None)\n"
        "def f():\n"
        "    return RNG.random()\n"
    )
    assert Reason.TIME_OR_RANDOM in _module_scan(
        "import random\n"
        "RNG = random.Random()\n"
        "R2 = RNG\n"
        "def f():\n"
        "    return R2.random()\n"
    )
    assert Reason.TIME_OR_RANDOM in _module_scan(
        "import random\n"
        "def f():\n"
        "    rng = random.Random()\n"
        "    return rng.random()\n"
    )
    assert _module_scan(
        "import random\n"
        "RNG = random.Random(42)\n"
        "def f():\n"
        "    return RNG.random()\n"
    ) == set()
    assert _module_scan(
        "import math\n"
        "M = math\n"
        "S = getattr(M, 'floor')\n"
        "def f():\n"
        "    return S(1.5)\n"
    ) == set()


def test_name_expressions_resolve_through_scope_lookup() -> None:
    assert Reason.IO_STATIC in _module_scan(
        "from pathlib import Path\n"
        "P = Path('a')\n"
        "def f(d):\n"
        "    return (d.get('k') or P).read_text()\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "def f(c, g):\n"
        "    return (open if c else g)('x')\n"
    )
    assert Reason.IO_STATIC in _module_scan(
        "import os\n"
        "def f(c, g):\n"
        "    return (os if c else g).getcwd()\n"
    )
    assert Reason.TIME_OR_RANDOM in _module_scan(
        "import time\n"
        "T = time.time\n"
        "def f(c, g):\n"
        "    return (T if c else g)()\n"
    )
    assert _module_scan(
        "def f(c, g, open):\n"
        "    return (open if c else g)('x')\n"
    ) == set()
    assert _module_scan(
        "def f(d, x):\n"
        "    return (d.get('k') or x).strip()\n"
    ) == set()
    assert _module_scan(
        "import math\n"
        "P = math\n"
        "S = getattr(P, 'floor')\n"
        "def f(c, g):\n"
        "    return (S if c else g)(1.5)\n"
    ) == set()


def test_delete_of_function_local_name_is_not_global_write() -> None:
    assert _module_scan(
        "import math\n"
        "def f():\n"
        "    m = math\n"
        "    del m\n"
        "    return 1\n"
    ) == set()
    assert _module_scan(
        "def f():\n"
        "    m = 1\n"
        "    del m\n"
        "    return 1\n"
    ) == set()
    assert _module_scan(
        "def f():\n"
        "    import math as m\n"
        "    del m\n"
        "    return 1\n"
    ) == set()
    path_del = (
        "from pathlib import Path\n"
        "def f():\n"
        "    p = Path('a')\n"
        "    del p\n"
        "    return 1\n"
    )
    assert Reason.GLOBAL_STATE not in codes(
        scan(path_del, path_del, old_module=path_del, new_module=path_del)
    )
    assert Reason.GLOBAL_STATE in _module_scan(
        "CFG = {}\n"
        "def f():\n"
        "    del CFG\n"
    )

"""Tests for seam_diff.pairer. Builds real temp git repos."""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path

from seam_diff.model import FunctionPair
from seam_diff.pairer import complexity, pair_functions


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _write(repo: Path, files: dict[str, str]) -> None:
    for f in repo.rglob("*.py"):
        rel = f.relative_to(repo).as_posix()
        if rel not in files:
            f.unlink()
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


def make_repo(tmp_path: Path, v1: dict[str, str], v2: dict[str, str]) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _write(repo, v1)
    base = _commit(repo, "base")
    _write(repo, v2)
    head = _commit(repo, "head")
    return repo, base, head


def by_qualname(pairs: list[FunctionPair], qualname: str) -> FunctionPair:
    matches = [p for p in pairs if p.qualname == qualname]
    assert len(matches) == 1, f"expected one pair for {qualname}, got {matches}"
    return matches[0]


def test_docstring_comment_whitespace_skipped(tmp_path):
    v1 = {"m.py": 'def f(x):\n    """old doc"""\n    return x + 1\n'}
    v2 = {"m.py": 'def f(x):\n    # a comment\n    """new doc"""\n\n    return x + 1\n'}
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    p = by_qualname(pairs, "f")
    assert p.status == "skipped"
    assert p.signature_compat == "same"


def test_body_change_modified_with_spans(tmp_path):
    v1 = {"m.py": "def f(x):\n    return x + 1\n"}
    v2 = {"m.py": "def f(x):\n    return x + 2\n"}
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    p = by_qualname(pairs, "f")
    assert p.status == "modified"
    assert p.id == "m.py::f"
    assert p.old_span is not None and p.old_span.start == 1 and p.old_span.end == 2
    assert p.new_span is not None and p.new_span.start == 1 and p.new_span.end == 2
    assert p.old_src is not None and "x + 1" in p.old_src
    assert p.new_src is not None and "x + 2" in p.new_src


def test_added_and_removed_functions(tmp_path):
    v1 = {"m.py": "def keep(x):\n    return x\n\ndef gone(x):\n    return x\n"}
    v2 = {"m.py": "def keep(x):\n    return x\n\ndef added(x):\n    return x * 2\n"}
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    assert by_qualname(pairs, "keep").status == "skipped"
    assert by_qualname(pairs, "gone").status == "deleted"
    assert by_qualname(pairs, "added").status == "new"
    gone = by_qualname(pairs, "gone")
    assert gone.new_src is None and gone.new_span is None
    assert gone.path == "m.py"
    added = by_qualname(pairs, "added")
    assert added.old_src is None and added.signature_compat is None


def test_file_rename_keeps_pairing(tmp_path):
    body_old = (
        "def f(x):\n"
        "    a = x + 1\n"
        "    b = x * 2\n"
        "    c = x - 3\n"
        "    d = x / 4\n"
        "    return a + b + c + d\n"
    )
    body_new = body_old.replace("x / 4", "x / 5")
    v1 = {"old.py": body_old}
    v2 = {"new.py": body_new}
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    p = by_qualname(pairs, "f")
    assert p.status == "modified"
    assert p.path == "new.py"
    assert p.old_path == "old.py"
    assert p.id == "new.py::f"


def test_function_moved_to_other_module(tmp_path):
    helper = "def util(x):\n    return x * 3\n"
    v1 = {"a.py": "def moved(x):\n    total = x + 1\n    return total * 2\n\n" + helper}
    v2 = {
        "a.py": helper,
        "b.py": "def moved(x):\n    total = x + 1\n    return total * 2 + 0\n",
    }
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    p = by_qualname(pairs, "moved")
    assert p.status == "moved"
    assert p.path == "b.py"
    assert p.old_path == "a.py"
    assert by_qualname(pairs, "util").status == "skipped"


def test_signature_compat_breaking(tmp_path):
    cases = {
        "removed": ("def f(a, b):\n    return a\n", "def f(a):\n    return a\n"),
        "renamed": ("def f(a, b):\n    return a\n", "def f(a, c):\n    return a\n"),
        "required": ("def f(a):\n    return a\n", "def f(a, b):\n    return a\n"),
        "reordered": ("def f(a, b):\n    return a\n", "def f(b, a):\n    return a\n"),
        "kind": ("def f(a, b=1):\n    return a\n", "def f(a, *, b):\n    return a\n"),
    }
    for name, (old, new) in cases.items():
        sub = tmp_path / name
        sub.mkdir()
        repo, base, head = make_repo(sub, {"m.py": old}, {"m.py": new})
        p = by_qualname(pair_functions(repo, base, head), "f")
        assert p.signature_compat == "breaking", name


def test_signature_compat_compatible(tmp_path):
    v1 = {"m.py": "def f(a, b=1):\n    return a\n"}
    v2 = {"m.py": "def f(a, b=1, *, c=2):\n    return a\n"}
    repo, base, head = make_repo(tmp_path, v1, v2)
    p = by_qualname(pair_functions(repo, base, head), "f")
    assert p.signature_compat == "compatible"
    assert p.status == "modified"


def test_signature_same(tmp_path):
    v1 = {"m.py": "def f(a, b=1):\n    return a + b\n"}
    v2 = {"m.py": "def f(a, b=1):\n    return a + b + 0\n"}
    repo, base, head = make_repo(tmp_path, v1, v2)
    p = by_qualname(pair_functions(repo, base, head), "f")
    assert p.signature_compat == "same"


def test_callable_kinds(tmp_path):
    v1 = {
        "m.py": (
            "async def afunc(x):\n    return x\n\n"
            "class C:\n"
            "    @staticmethod\n"
            "    def stat(x):\n        return x\n\n"
            "    def meth(self, x):\n        return x\n\n"
            "def plain(x):\n    return x\n"
        )
    }
    v2 = {
        "m.py": (
            "async def afunc(x):\n    return x + 1\n\n"
            "class C:\n"
            "    @staticmethod\n"
            "    def stat(x):\n        return x + 1\n\n"
            "    def meth(self, x):\n        return x + 1\n\n"
            "def plain(x):\n    return x + 1\n"
        )
    }
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    assert by_qualname(pairs, "afunc").callable_kind == "async"
    assert by_qualname(pairs, "C.stat").callable_kind == "staticmethod"
    assert by_qualname(pairs, "C.meth").callable_kind == "method"
    assert by_qualname(pairs, "plain").callable_kind == "function"


def test_queued_via_private_helper(tmp_path):
    v1 = {
        "m.py": (
            "def _helper(x):\n    return x * 2\n\n"
            "def pub(x):\n    return _helper(x) + 1\n"
        )
    }
    v2 = {
        "m.py": (
            "def _helper(x):\n    return x * 3\n\n"
            "def pub(x):\n    return _helper(x) + 1\n"
        )
    }
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    helper = by_qualname(pairs, "_helper")
    caller = by_qualname(pairs, "pub")
    assert helper.status == "modified"
    assert caller.status == "modified"
    assert caller.queued_via == "_helper"


def test_non_python_change_yields_nothing(tmp_path):
    v1 = {"m.py": "def f(x):\n    return x\n", "notes.txt": "hello\n"}
    v2 = {"m.py": "def f(x):\n    return x\n", "notes.txt": "world\n"}
    repo, base, head = make_repo(tmp_path, v1, v2)
    assert pair_functions(repo, base, head) == []


def test_results_sorted_by_id(tmp_path):
    v1 = {"m.py": "def zeta(x):\n    return x\n\ndef alpha(x):\n    return x\n"}
    v2 = {"m.py": "def zeta(x):\n    return x + 1\n\ndef alpha(x):\n    return x + 1\n"}
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    ids = [p.id for p in pairs]
    assert ids == sorted(ids)
    assert ids == ["m.py::alpha", "m.py::zeta"]


def test_unparsable_file_skipped(tmp_path):
    v1 = {"m.py": "def f(x):\n    return x\n"}
    v2 = {"m.py": "def f(x):\n    return x + 1\n", "bad.py": "def broken(:\n"}
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    assert all(p.path != "bad.py" for p in pairs)
    assert by_qualname(pairs, "f").status == "modified"


def test_complexity_counts_branches():
    src = (
        "def f(x):\n"
        "    if x:\n"
        "        for i in x:\n"
        "            while i:\n"
        "                i -= 1\n"
        "    try:\n"
        "        y = x or 1\n"
        "    except ValueError:\n"
        "        y = [i for i in x if i]\n"
        "    return y if x else 0\n"
    )
    node = ast.parse(src).body[0]
    # if(1) for(1) while(1) except(1) or->BoolOp(1) comp-if(1) ternary(1) + base 1 = 8
    assert complexity(node) == 8


def test_signature_compat_positional_rules(tmp_path):
    body = "    return a\n"
    cases = {
        # compatible
        "c_append_default": ("def f(a, b=1):\n" + body, "def f(a, b=1, c=2):\n" + body, "compatible"),
        "c_append_default_nodefault_old": ("def f(a):\n" + body, "def f(a, b=1):\n" + body, "compatible"),
        "c_add_vararg": ("def f(a):\n" + body, "def f(a, *args):\n" + body, "compatible"),
        "c_add_kwarg": ("def f(a):\n" + body, "def f(a, **kw):\n" + body, "compatible"),
        "c_posonly_to_pos": ("def f(a, /, b):\n" + body, "def f(a, b):\n" + body, "compatible"),
        "c_kwonly_reorder": ("def f(a, *, x=1, y=2):\n" + body, "def f(a, *, y=2, x=1):\n" + body, "compatible"),
        "c_kwonly_add_default": ("def f(a, *, x=1):\n" + body, "def f(a, *, x=1, y=2):\n" + body, "compatible"),
        "c_default_added": ("def f(a, b):\n" + body, "def f(a, b=1):\n" + body, "compatible"),
        "c_kwonly_promoted": ("def f(a, *, k=1):\n" + body, "def f(a, k=1):\n" + body, "compatible"),
        "c_kwonly_required_promoted": ("def f(a, *, k):\n" + body, "def f(a, k):\n" + body, "compatible"),
        "b_kwonly_promoted_default_lost": ("def f(a, *, k=1):\n" + body, "def f(a, k):\n" + body, "breaking"),
        "b_kwonly_promoted_to_posonly": ("def f(a, *, k=1):\n" + body, "def f(a, k=1, /):\n" + body, "breaking"),
        # breaking
        "b_insert_front": ("def f(a=1, b=2):\n" + body, "def f(x=0, a=1, b=2):\n" + body, "breaking"),
        "b_insert_middle": ("def f(a, b, c):\n    return a\n", "def f(a, x, b, c):\n    return a\n", "breaking"),
        "b_before_vararg": ("def f(a, *args):\n" + body, "def f(a, x=1, *args):\n" + body, "breaking"),
        "b_default_lost": ("def f(a, b=1):\n" + body, "def f(a, b):\n" + body, "breaking"),
        "b_pos_to_posonly": ("def f(a, b):\n" + body, "def f(a, /, b):\n" + body, "breaking"),
        "b_remove_vararg": ("def f(a, *args):\n" + body, "def f(a):\n" + body, "breaking"),
        "b_remove_kwarg": ("def f(a, **kw):\n" + body, "def f(a):\n" + body, "breaking"),
        "b_kwonly_default_lost": ("def f(a, *, k=1):\n" + body, "def f(a, *, k):\n" + body, "breaking"),
        "b_kwonly_removed": ("def f(a, *, k=1):\n" + body, "def f(a):\n" + body, "breaking"),
        "b_kwonly_renamed": ("def f(a, *, x=1):\n" + body, "def f(a, *, y=1):\n" + body, "breaking"),
        "b_positional_to_kwonly": ("def f(a, b=1):\n" + body, "def f(a, *, b):\n" + body, "breaking"),
    }
    repo, base, head = make_repo(
        tmp_path,
        {f"m_{k}.py": v[0] for k, v in cases.items()},
        {f"m_{k}.py": v[1] for k, v in cases.items()},
    )
    pairs = {p.id: p for p in pair_functions(repo, base, head)}
    for name, (_, _, want) in cases.items():
        p = pairs[f"m_{name}.py::f"]
        assert p.signature_compat == want, name


def test_signature_same_unchanged(tmp_path):
    v1 = {"m.py": "def f(a, b=1):\n    return a + b\n"}
    v2 = {"m.py": "def f(a, b=1):\n    return a + b + 0\n"}
    repo, base, head = make_repo(tmp_path, v1, v2)
    assert by_qualname(pair_functions(repo, base, head), "f").signature_compat == "same"


def test_decorator_default_annotation_nested_modified(tmp_path):
    v1 = {
        "m.py": (
            "def f(x):\n    return x\n\n"
            "def g(x: int) -> int:\n    return x\n\n"
            "def h(x):\n    def inner():\n        return 1\n    return inner()\n"
        )
    }
    v2 = {
        "m.py": (
            "import functools\n\n"
            "@functools.cache\n"
            "def f(x=1):\n    return x\n\n"
            "def g(x: int = 3) -> int:\n    return x\n\n"
            "def h(x):\n    def inner():\n        return 2\n    return inner()\n"
        )
    }
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    for q in ("f", "g", "h"):
        assert by_qualname(pairs, q).status == "modified", q


def test_decorated_span_start(tmp_path):
    v1 = {"m.py": "def f(x):\n    return x\n"}
    v2 = {"m.py": "import functools\n\n\n@functools.cache\ndef f(x):\n    return x + 1\n"}
    repo, base, head = make_repo(tmp_path, v1, v2)
    p = by_qualname(pair_functions(repo, base, head), "f")
    assert p.new_span is not None and p.new_span.start == 4
    assert p.new_src is not None and p.new_src.startswith("@functools.cache")


def test_classmethod_kind(tmp_path):
    v1 = {"m.py": "class C:\n    @classmethod\n    def make(cls, x):\n        return x\n"}
    v2 = {"m.py": "class C:\n    @classmethod\n    def make(cls, x):\n        return x + 1\n"}
    repo, base, head = make_repo(tmp_path, v1, v2)
    p = by_qualname(pair_functions(repo, base, head), "C.make")
    assert p.callable_kind == "method"


def test_whole_file_add_and_delete(tmp_path):
    v1 = {"keep.py": "def k(x):\n    return x\n", "old.py": "def o(x):\n    return x\n"}
    v2 = {"keep.py": "def k(x):\n    return x\n", "new.py": "def n(x):\n    return x * 2\n"}
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    assert by_qualname(pairs, "o").status == "deleted"
    assert by_qualname(pairs, "o").path == "old.py"
    assert by_qualname(pairs, "n").status == "new"
    assert by_qualname(pairs, "n").path == "new.py"
    assert all(p.path != "keep.py" for p in pairs)


def test_non_ascii_filename(tmp_path):
    v1 = {"café.py": "def f(x):\n    return x\n"}
    v2 = {"café.py": "def f(x):\n    return x + 1\n"}
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    p = by_qualname(pairs, "f")
    assert p.status == "modified"
    assert p.path == "café.py"


def test_latin1_pep263_source(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    src1 = "# -*- coding: latin-1 -*-\n# caf\xe9\n\ndef f(x):\n    return x + 1\n"
    (repo / "m.py").write_bytes(src1.encode("latin-1"))
    base = _commit(repo, "base")
    (repo / "m.py").write_bytes(src1.replace("x + 1", "x + 2").encode("latin-1"))
    head = _commit(repo, "head")
    pairs = pair_functions(repo, base, head)
    p = by_qualname(pairs, "f")
    assert p.status == "modified"
    assert p.new_src is not None and "x + 2" in p.new_src


def test_u2028_in_string_does_not_shift_lines(tmp_path):
    v1 = {"m.py": 'NOTE = "a\u2028b"\n\n\ndef f(x):\n    return x\n'}
    v2 = {"m.py": 'NOTE = "a\u2028b"\n\n\ndef f(x):\n    return x + 1\n'}
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    p = by_qualname(pairs, "f")
    assert p.status == "modified"
    assert p.new_span is not None and p.new_span.start == 4 and p.new_span.end == 5
    assert p.new_src is not None and "return x + 1" in p.new_src
    ast.parse(p.new_src)


def test_method_with_column_zero_string_src_parses(tmp_path):
    body = (
        "class C:\n"
        "    def m(self):\n"
        "        s = '''first\n"
        "second at column zero\n"
        "'''\n"
        "        return s\n"
    )
    v1 = {"m.py": body}
    v2 = {"m.py": body.replace("return s", "return s + 'x'")}
    repo, base, head = make_repo(tmp_path, v1, v2)
    p = by_qualname(pair_functions(repo, base, head), "C.m")
    assert p.status == "modified"
    assert p.new_src is not None
    ast.parse(p.new_src)
    assert "second at column zero" in p.new_src


def test_moved_matching_uses_qualname(tmp_path):
    v1 = {"a.py": "class C:\n    def f(self):\n        total = self.x + 1\n        return total * 2\n"}
    v2 = {
        "a.py": "class D:\n    def f(self):\n        total = self.x + 1\n        return total * 2\n",
        "b.py": "class C:\n    def f(self):\n        total = self.x + 1\n        return total * 2 + 0\n",
    }
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    moved = [p for p in pairs if p.status == "moved"]
    assert len(moved) == 1
    assert moved[0].qualname == "C.f"
    assert moved[0].path == "b.py"
    assert moved[0].old_path == "a.py"
    # C.f in a.py was deleted, D.f in a.py is new: neither may pair as moved
    assert by_qualname(pairs, "D.f").status == "new"



def test_private_class_qualname_not_queued(tmp_path):
    v1 = {
        "m.py": (
            "def _helper(x):\n    return x * 2\n\n"
            "class _Priv:\n    def run(self):\n        return _helper(1)\n"
        )
    }
    v2 = {
        "m.py": (
            "def _helper(x):\n    return x * 3\n\n"
            "class _Priv:\n    def run(self):\n        return _helper(1)\n"
        )
    }
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = pair_functions(repo, base, head)
    assert by_qualname(pairs, "_helper").status == "modified"
    assert by_qualname(pairs, "_Priv.run").status == "skipped"


def test_overload_stub_not_paired(tmp_path):
    v1 = {
        "m.py": (
            "from typing import overload\n"
            "@overload\n"
            "def f(x: int) -> int: ...\n"
            "def f(x):\n    return x\n"
        )
    }
    v2 = {
        "m.py": (
            "from typing import overload\n"
            "@overload\n"
            "def f(x: int) -> int: ...\n"
            "def f(x):\n    return x + 1\n"
        )
    }
    repo, base, head = make_repo(tmp_path, v1, v2)
    pairs = [p for p in pair_functions(repo, base, head) if p.qualname == "f"]
    assert len(pairs) == 1
    assert pairs[0].status == "modified"

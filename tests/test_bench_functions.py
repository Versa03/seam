"""Checks for the 30 synthetic unannotated benchmark functions."""
import ast
import importlib
import inspect
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FUNCTIONS_DIR = ROOT / "bench" / "synth" / "functions"
MODULES = sorted(FUNCTIONS_DIR.glob("f*.py"))

VALID_CALLS = {
    "slug_words": (("Hello, World!",), {}, "hello-world"),
    "parse_kv_pair": (("name = Ada",), {}, ("name", "Ada")),
    "snake_to_title": (("http_status",), {}, "Http Status"),
    "strip_comment_lines": (("# header\nx = 1  # note\n\ny = 2\n",), {}, ["x = 1", "y = 2"]),
    "parse_iso_date": (("2024-02-29",), {}, (2024, 2, 29)),
    "initials_of": (("Ada Lovelace",), {}, "AL"),
    "validate_username": (("ada_99",), {}, True),
    "mask_email": (("ada@example.com",), {}, "a*a@example.com"),
    "clamp_percent": ((120,), {}, 100),
    "round_to_step": ((17, 5), {}, 15),
    "int_to_base": ((255, 16), {}, "ff"),
    "discount_price": ((2000, 10), {}, 1800),
    "quadratic_roots": ((1, -3, 2), {}, (1.0, 2.0)),
    "split_bill": ((1000, 3), {}, (333, 1)),
    "group_by_key": (
        ([{"k": "a", "v": 1}, {"k": "b"}, {"k": "a", "v": 2}], "k"),
        {},
        {"a": [{"k": "a", "v": 1}, {"k": "a", "v": 2}], "b": [{"k": "b"}]},
    ),
    "dedupe_preserve": (([1, 2, 1, 3, 2],), {}, [1, 2, 3]),
    "chunk_list": (([1, 2, 3, 4, 5], 2), {}, [[1, 2], [3, 4], [5]]),
    "merge_defaults": (({"a": 1, "b": 2}, {"b": None, "c": 3}), {}, {"a": 1, "b": 2, "c": 3}),
    "flatten_once": (([1, [2, 3], (4,), None],), {}, [1, 2, 3, 4]),
    "sum_by_key": (([{"n": 1}, {"n": 2.5}, {"n": "x"}, {"other": 4}], "n"), {}, 3.5),
    "format_template": (("Hello {name}!", {"name": "Ada"}), {}, "Hello Ada!"),
    "compare_versions": (("1.2.3", "1.10.0"), {}, -1),
    "add_days": (("2024-02-28", 2), {}, "2024-03-01"),
    "list_at": (([10, 20, 30], -1), {}, 30),
    "get_path": (({"a": {"b": {"c": 4}}}, "a.b.c"), {}, 4),
    "normalize_label": (("  My Label  ",), {}, "my label"),
    "make_greeting": ((), {"name": "Ada", "excited": True}, "Hello, Ada!"),
    "safe_divide": ((7, 2), {}, 3.5),
    "truncate_text": (("hello world", 8), {}, "hello..."),
    "apply_tax": ((100, 0.15), {}, 15.0),
}

INVALID_CALLS = {
    "parse_kv_pair": [
        (("noequals",), {}, ValueError),
        (("=value",), {}, ValueError),
    ],
    "parse_iso_date": [
        (("2024-02-30",), {}, ValueError),
        (("+100-+1-+2",), {}, ValueError),
        (("0000-01-01",), {}, ValueError),
    ],
    "initials_of": [((123,), {}, ValueError)],
    "validate_username": [(("ab",), {}, ValueError)],
    "mask_email": [(("ada.example.com",), {}, ValueError)],
    "clamp_percent": [((5, 10, 0), {}, ValueError)],
    "round_to_step": [((10, 0), {}, ValueError)],
    "int_to_base": [((10, 1), {}, ValueError)],
    "discount_price": [
        ((-1, 10), {}, ValueError),
        ((True, 10), {}, ValueError),
    ],
    "quadratic_roots": [((0, 1, 1), {}, ValueError)],
    "split_bill": [
        ((100, 0), {}, ValueError),
        ((100, True), {}, ValueError),
    ],
    "group_by_key": [(({"k": "a"}, "k"), {}, ValueError)],
    "dedupe_preserve": [(("abc",), {}, ValueError)],
    "chunk_list": [
        (([1, 2], 0), {}, ValueError),
        (([1, 2], True), {}, ValueError),
    ],
    "merge_defaults": [(([], {}), {}, ValueError)],
    "flatten_once": [((5,), {}, ValueError)],
    "sum_by_key": [(("notlist", "n"), {}, ValueError)],
    "format_template": [
        (("Hello", {"name": "Ada"}), {}, ValueError),
        (("Hello {name", {"name": "Ada"}), {}, ValueError),
    ],
    "compare_versions": [(("1.2", "1.2.3"), {}, ValueError)],
    "add_days": [(("2024-13-01", 1), {}, ValueError)],
    "list_at": [
        (([1, 2], 5), {}, IndexError),
        (([], 0), {}, IndexError),
        ((1, 2), {}, ValueError),
    ],
    "get_path": [(({}, ""), {}, ValueError)],
    "normalize_label": [
        ((123,), {}, TypeError),
        (("x",), {"lower": 1}, TypeError),
    ],
    "make_greeting": [
        ((), {"name": 42}, TypeError),
        ((), {"excited": 1}, TypeError),
    ],
    "safe_divide": [(("x", 2), {}, ValueError)],
    "truncate_text": [
        (("abc", 0), {}, ValueError),
        (("abc", True), {}, ValueError),
    ],
    "apply_tax": [
        ((-1, 0.2), {}, ValueError),
        ((100, 1.5), {}, ValueError),
    ],
}

BRANCH_NODES = (ast.If, ast.For, ast.While, ast.Try)


def short_name(path):
    return path.stem.split("_", 1)[1]


def load_module(path):
    return importlib.import_module(f"bench.synth.functions.{path.stem}")


def test_thirty_benchmark_modules_are_numbered():
    names = [path.name for path in MODULES]
    assert names == [name for name in names if name.startswith("f")]
    assert len(names) == 30
    numbers = sorted(int(name[1:3]) for name in names)
    assert numbers == list(range(1, 31))


def test_each_module_defines_one_unannotated_short_pure_function():
    for path in MODULES:
        name = short_name(path)
        source = path.read_text(encoding="utf-8")
        module = load_module(path)
        functions = [obj for _, obj in vars(module).items() if inspect.isfunction(obj)]
        public = [obj for key, obj in vars(module).items()
                  if not key.startswith("_") and inspect.isfunction(obj)]
        assert len(functions) == 1, path.name
        assert len(public) == 1, path.name
        assert public[0].__name__ == name, path.name

        fn = public[0]
        signature = inspect.signature(fn)
        assert signature.return_annotation is inspect.Signature.empty, path.name
        for param in signature.parameters.values():
            assert param.annotation is inspect.Parameter.empty, path.name

        assert isinstance(fn.__doc__, str) and fn.__doc__.strip(), path.name
        module_lines = source.splitlines()
        assert 8 <= len(module_lines) <= 40, path.name
        fn_lines = inspect.getsourcelines(fn)[0]
        assert 8 <= len(fn_lines) <= 40, path.name

        tree = ast.parse(source)
        arg_nodes = [node for node in ast.walk(tree) if isinstance(node, ast.arg)]
        assert all(node.annotation is None for node in arg_nodes), path.name
        defs = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
        assert all(node.returns is None for node in defs), path.name
        branches = [node for node in ast.walk(tree) if isinstance(node, BRANCH_NODES)]
        assert len(branches) >= 2, path.name

        assert "import os" not in source, path.name
        assert "open(" not in source, path.name
        assert "time" not in source, path.name
        assert "random" not in source, path.name


def test_valid_calls_cover_every_function():
    assert set(VALID_CALLS) == {short_name(path) for path in MODULES}
    for path in MODULES:
        name = short_name(path)
        module = load_module(path)
        fn = getattr(module, name)
        args, kwargs, expected = VALID_CALLS[name]
        assert fn(*args, **kwargs) == expected, name


def test_invalid_calls_raise_by_design():
    assert set(INVALID_CALLS) <= set(VALID_CALLS)
    for name, cases in INVALID_CALLS.items():
        path = next(path for path in MODULES if short_name(path) == name)
        module = load_module(path)
        fn = getattr(module, name)
        for args, kwargs, exc_type in cases:
            with pytest.raises(exc_type):
                fn(*args, **kwargs)


def test_invalid_calls_cover_every_raising_function():
    raising = set()
    for path in MODULES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(isinstance(node, ast.Raise) for node in ast.walk(tree)):
            raising.add(short_name(path))
    assert raising == set(INVALID_CALLS)

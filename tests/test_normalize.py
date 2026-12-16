import math

from seam_diff.normalize import normalize


def test_bool_int_float_typenames_differ():
    b = normalize(True)
    i = normalize(1)
    f = normalize(1.0)
    assert b == ("bool", "builtins.bool", True)
    assert i == ("int", "builtins.int", 1)
    assert f == ("float", "builtins.float", 1.0)
    assert b[1] != i[1] != f[1]
    assert normalize(False) == ("bool", "builtins.bool", False)


def test_scalars_and_subclasses():
    class MyInt(int):
        pass

    class MyStr(str):
        pass

    class MyList(list):
        pass

    mi = normalize(MyInt(3))
    assert mi[0] == "int"
    assert mi[1] == f"{MyInt.__module__}.{MyInt.__qualname__}"
    assert mi[2] == 3 and type(mi[2]) is int

    ms = normalize(MyStr("hi"))
    assert ms[0] == "str"
    assert ms[1] == f"{MyStr.__module__}.{MyStr.__qualname__}"
    assert ms[2] == "hi" and type(ms[2]) is str

    ml = normalize(MyList([1, 2]))
    assert ml[0] == "list"
    assert ml[1] == f"{MyList.__module__}.{MyList.__qualname__}"
    assert ml[2] == [normalize(1), normalize(2)]

    assert normalize(None) == ("none", "builtins.NoneType", None)
    assert normalize(b"ab") == ("bytes", "builtins.bytes", b"ab")
    assert normalize(bytearray(b"ab")) == ("bytes", "builtins.bytearray", b"ab")
    assert normalize(1 + 2j) == ("complex", "builtins.complex", (1.0, 2.0))


def test_dict_and_set_payloads_sorted():
    d = normalize({"b": 2, "a": 1, "c": 3})
    assert d[0] == "dict"
    assert [pair[0][2] for pair in d[2]] == ["a", "b", "c"]
    assert [pair[1][2] for pair in d[2]] == [1, 2, 3]

    s = normalize({3, 1, 2})
    assert s[0] == "set"
    assert [child[2] for child in s[2]] == [1, 2, 3]

    fs = normalize(frozenset({"b", "a"}))
    assert fs[0] == "frozenset"
    assert [child[2] for child in fs[2]] == ["a", "b"]


def test_set_sorting_unsorted_iteration():
    values = {-1, 100, 2, 0}
    assert list(values) != [-1, 0, 100, 2]
    node = normalize(values)
    assert node[0] == "set"
    assert [child[2] for child in node[2]] == [-1, 0, 100, 2]

    words = {"b", "aa", "a"}
    wnode = normalize(words)
    expected = sorted((normalize(w) for w in words), key=repr)
    assert wnode[2] == expected
    assert [child[2] for child in wnode[2]] == ["a", "aa", "b"]


def test_huge_int_sort_key_does_not_raise():
    big = 10**5000
    node = normalize({big, big + 1})
    assert node[0] == "set"
    assert len(node[2]) == 2
    assert all(child[0] == "int" for child in node[2])

    d = normalize({big: "a", big + 1: "b"})
    assert d[0] == "dict"
    assert len(d[2]) == 2

    single = normalize([big])
    assert single[2][0][0] == "int"
    assert single[2][0][2] == big


def test_scalar_subclass_overrides_are_ignored():
    class BadInt(int):
        def __int__(self):
            raise RuntimeError("no int")

    class ExitInt(int):
        def __int__(self):
            raise SystemExit(7)

    class BadFloat(float):
        def __float__(self):
            raise RuntimeError("no float")

    class BadComplex(complex):
        @property
        def real(self):
            raise RuntimeError("no real")

        @property
        def imag(self):
            raise RuntimeError("no imag")

    class BadBytes(bytes):
        def __bytes__(self):
            raise RuntimeError("no bytes")

    class BadStr(str):
        def __str__(self):
            raise RuntimeError("no str")

    class BadArgs(Exception):
        @property
        def args(self):
            raise RuntimeError("no args")

    bi = normalize(BadInt(3))
    assert bi[0] == "int"
    assert bi[2] == 3 and type(bi[2]) is int

    ei = normalize(ExitInt(4))
    assert ei[0] == "int"
    assert ei[2] == 4

    bf = normalize(BadFloat(1.5))
    assert bf[0] == "float"
    assert bf[2] == 1.5

    bc = normalize(BadComplex(1, 2))
    assert bc[0] == "complex"
    assert bc[2] == (1.0, 2.0)

    bb = normalize(BadBytes(b"ab"))
    assert bb[0] == "bytes"
    assert bb[2] == b"ab" and type(bb[2]) is bytes

    bs = normalize(BadStr("hi"))
    assert bs[0] == "str"
    assert bs[2] == "hi" and type(bs[2]) is str

    ba = normalize(BadArgs(1, 2))
    assert ba[0] == "exc"
    assert ba[2][1] == [normalize(1), normalize(2)]


def test_exception_args_cycle_node():
    e = ValueError("x")
    e.args = (e,)
    node = normalize(e)
    assert node[0] == "exc"
    assert node[2][0] == "builtins.ValueError"
    assert node[2][1][0] == ("cycle", "builtins.ValueError", None)


def test_dict_equal_nf_keys_tie_break_on_value():
    class K:
        def __init__(self, x):
            self.x = x

        def __repr__(self):
            return "K"

    a = K(1)
    b = K(1)
    d1 = {a: 2, b: 1}
    d2 = {b: 1, a: 2}
    n1 = normalize(d1)
    n2 = normalize(d2)
    assert n1 == n2
    assert [pair[1][2] for pair in n1[2]] == [1, 2]


def test_cycle_node():
    a = []
    a.append(a)
    node = normalize(a)
    assert node[0] == "list"
    child = node[2][0]
    assert child == ("cycle", "builtins.list", None)

    d = {}
    d["self"] = d
    dnode = normalize(d)
    assert dnode[2][0][1] == ("cycle", "builtins.dict", None)


def test_depth_node():
    x = 0
    for _ in range(60):
        x = [x]
    node = normalize(x)
    lists = 0
    while node[0] == "list":
        lists += 1
        assert len(node[2]) == 1
        node = node[2][0]
    assert node[0] == "depth"
    assert node[2] is None
    assert lists == 51


def test_generator_items_and_stop():
    def g():
        yield 1
        yield 2
        yield 3

    node = normalize(g())
    assert node[0] == "gen"
    assert node[1] == "builtins.generator"
    items, terminal = node[2]
    assert items == [normalize(1), normalize(2), normalize(3)]
    assert terminal == ("stop",)


def test_generator_raise_terminal():
    def g():
        yield "a"
        raise ValueError("x")

    node = normalize(g())
    assert node[0] == "gen"
    items, terminal = node[2]
    assert items == [normalize("a")]
    assert terminal == ("raise", "builtins.ValueError")


def test_infinite_generator_truncated_at_1000():
    seen = []

    def g():
        i = 0
        while True:
            seen.append(i)
            yield i
            i += 1

    node = normalize(g())
    assert node[0] == "gen"
    items, terminal = node[2]
    assert len(items) == 1000
    assert items[0] == normalize(0)
    assert items[-1] == normalize(999)
    assert terminal == ("truncated",)
    assert len(seen) == 1000


def test_object_dict_and_slots():
    class WithDict:
        def __init__(self):
            self.b = 2
            self.a = 1

    node = normalize(WithDict())
    assert node[0] == "obj"
    assert node[1] == f"{WithDict.__module__}.{WithDict.__qualname__}"
    assert [name for name, _ in node[2]] == ["a", "b"]
    assert node[2][0][1] == normalize(1)

    class Slotted:
        __slots__ = ("z", "a")

        def __init__(self):
            self.z = "z"
            self.a = [1]

    snode = normalize(Slotted())
    assert snode[0] == "obj"
    assert [name for name, _ in snode[2]] == ["a", "z"]
    assert snode[2][0][1] == normalize([1])
    assert snode[2][1][1] == normalize("z")


def test_nan_and_negative_zero_survive():
    nan_node = normalize(float("nan"))
    assert nan_node[0] == "float"
    assert nan_node[1] == "builtins.float"
    assert math.isnan(nan_node[2])

    neg = normalize(-0.0)
    assert neg[0] == "float"
    assert math.copysign(1.0, neg[2]) == -1.0


def test_exception_callable_and_opaque():
    exc = normalize(ValueError("bad"))
    assert exc[0] == "exc"
    assert exc[1] == "builtins.ValueError"
    assert exc[2] == ("builtins.ValueError", [normalize("bad")])

    assert normalize(len) == ("callable", "builtins.builtin_function_or_method", "builtins.len")
    assert normalize(dict)[0] == "callable"
    assert normalize(dict)[2] == "builtins.dict"

    def fn():
        pass

    assert normalize(fn)[2] == f"{fn.__module__}.{fn.__qualname__}"

    import math as math_module

    op = normalize(math_module)
    assert op[0] == "opaque"
    assert op[2].startswith("<module")
    assert len(op[2]) <= 200
    assert normalize(object())[0] == "opaque"
    assert normalize(range(3))[0] == "opaque"

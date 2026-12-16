"""One test per comparison rule in docs/CONTRACTS.md section 3."""
from __future__ import annotations

from seam_diff.compare import compare, nf_equal
from seam_diff.model import Observation


def ret(payload, *, tag="int", typename="builtins.int", mutated=None):
    return Observation(kind="return", value_nf=(tag, typename, payload), mutated_nf=mutated)


def raised(exc_type, exc_msg=None, *, mutated=None):
    return Observation(kind="raise", exc_type=exc_type, exc_msg=exc_msg, mutated_nf=mutated)


def cmp(old, new, *, float_tol=None, compare_messages=False):
    return compare(old, new, float_tol=float_tol, compare_messages=compare_messages)


def test_kind_differs():
    assert cmp(ret(1), raised("builtins.ValueError")) == "kind"
    assert cmp(raised("builtins.ValueError"), Observation(kind="timeout")) == "kind"
    assert cmp(Observation(kind="crash"), Observation(kind="timeout")) == "kind"


def test_same_kind_same_outcome_gives_none():
    assert cmp(ret(1), ret(1)) is None
    assert cmp(raised("builtins.ValueError", "boom"), raised("builtins.ValueError", "boom")) is None
    assert cmp(Observation(kind="timeout"), Observation(kind="timeout")) is None


def test_exc_type_differs():
    assert cmp(raised("builtins.ValueError"), raised("builtins.TypeError")) == "exc_type"


def test_message_only_when_compared():
    old = raised("builtins.ValueError", "boom")
    new = raised("builtins.ValueError", "bang")
    assert cmp(old, new) is None
    assert cmp(old, new, compare_messages=True) == "message"


def test_value_int_vs_float_vs_bool():
    assert cmp(ret(1), ret(1.0, tag="float", typename="builtins.float")) == "value"
    assert cmp(ret(True, tag="bool", typename="builtins.bool"), ret(1)) == "value"
    assert cmp(ret(1), ret(2)) == "value"
    assert cmp(ret(1), ret(1, typename="builtins.int")) is None


def test_value_checked_before_mutation():
    old = ret(1, mutated=("int", "builtins.int", 9))
    new = ret(2, mutated=("int", "builtins.int", 9))
    assert cmp(old, new) == "value"


def test_nan_equals_nan():
    nan = float("nan")
    f = lambda v: ("float", "builtins.float", v)
    assert nf_equal(f(nan), f(nan), float_tol=None)
    assert not nf_equal(f(nan), f(1.0), float_tol=None)
    assert not nf_equal(f(1.0), f(nan), float_tol=None)
    assert nf_equal(("list", "builtins.list", [f(nan)]),
                    ("list", "builtins.list", [f(nan)]), float_tol=None)
    assert not nf_equal(("list", "builtins.list", [f(nan), f(1.0)]),
                        ("list", "builtins.list", [f(nan), f(2.0)]), float_tol=None)


def test_negative_zero_differs_from_zero():
    f = lambda v: ("float", "builtins.float", v)
    assert not nf_equal(f(-0.0), f(0.0), float_tol=None)
    assert nf_equal(f(0.0), f(0.0), float_tol=None)
    assert nf_equal(f(-0.0), f(-0.0), float_tol=None)
    assert cmp(ret(-0.0, tag="float", typename="builtins.float"),
               ret(0.0, tag="float", typename="builtins.float")) == "value"


def test_float_tol_makes_close_values_equal():
    f = lambda v: ("float", "builtins.float", v)
    assert not nf_equal(f(1.0), f(1.0000001), float_tol=None)
    assert nf_equal(f(1.0), f(1.0000001), float_tol=1e-3)
    assert not nf_equal(f(1.0), f(2.0), float_tol=1e-3)
    assert nf_equal(f(-0.0), f(0.0), float_tol=1e-9)
    assert cmp(ret(1.0, tag="float", typename="builtins.float"),
               ret(1.0000001, tag="float", typename="builtins.float"),
               float_tol=1e-3) is None


def test_complex_compared_per_part():
    c = lambda r, i: ("complex", "builtins.complex", (r, i))
    assert nf_equal(c(1.0, 2.0), c(1.0, 2.0), float_tol=None)
    assert not nf_equal(c(1.0, 2.0), c(1.0, 2.5), float_tol=None)
    assert not nf_equal(c(1.0, 2.0), c(1.00001, 2.0), float_tol=None)
    assert nf_equal(c(1.0, 2.0), c(1.00001, 2.0), float_tol=1e-3)


def test_nested_containers():
    node = lambda tag, tn, payload: (tag, tn, payload)
    a = node("list", "builtins.list", [node("int", "builtins.int", 1),
                                       node("list", "builtins.list", [node("int", "builtins.int", 2)])])
    b = node("list", "builtins.list", [node("int", "builtins.int", 1),
                                       node("list", "builtins.list", [node("int", "builtins.int", 3)])])
    assert not nf_equal(a, b, float_tol=None)
    assert nf_equal(a, a, float_tol=None)
    assert cmp(ret(None, tag="none", typename="NoneType", mutated=a),
               ret(None, tag="none", typename="NoneType", mutated=b)) == "mutation"
    shorter = node("list", "builtins.list", [node("int", "builtins.int", 1)])
    assert not nf_equal(a, shorter, float_tol=None)


def test_dict_payload_children_compare_in_order():
    # the worker emits dict payloads sorted by repr(key NF), so in-order is enough
    i1 = ("int", "builtins.int", 1)
    i0 = ("int", "builtins.int", 0)
    i5 = ("int", "builtins.int", 5)
    s = ("str", "builtins.str", "k")
    payload = [(s, i1), (i0, i5)]
    a = ("dict", "builtins.dict", payload)
    assert nf_equal(a, ("dict", "builtins.dict", list(payload)), float_tol=None)
    assert not nf_equal(a, ("dict", "builtins.dict", payload[:-1]), float_tol=None)
    assert not nf_equal(a, ("dict", "builtins.dict", [(i0, i5), (s, i1)]), float_tol=None)
    assert not nf_equal(a, ("dict", "builtins.dict", [(s, i5), (i0, i1)]), float_tol=None)


def test_set_payload_children_compare_in_order():
    # the worker emits set payloads sorted by repr(child), so in-order is enough
    x = ("int", "builtins.int", 1)
    y = ("int", "builtins.int", 2)
    assert nf_equal(("set", "builtins.set", [x, y]), ("set", "builtins.set", [x, y]),
                    float_tol=None)
    assert not nf_equal(("set", "builtins.set", [x, y]), ("set", "builtins.set", [y, x]),
                        float_tol=None)
    assert not nf_equal(("set", "builtins.set", [x]), ("set", "builtins.set", [x, y]),
                        float_tol=None)


def test_typename_must_match_exactly():
    plain = ("list", "builtins.list", [("int", "builtins.int", 1)])
    sub = ("list", "myapp.MyList", [("int", "builtins.int", 1)])
    assert not nf_equal(plain, sub, float_tol=None)


def test_mutation_differs_for_return_and_raise():
    m_a = ("tuple", "builtins.tuple", [("int", "builtins.int", 1)])
    m_b = ("tuple", "builtins.tuple", [("int", "builtins.int", 2)])
    assert cmp(ret(1, mutated=m_a), ret(1, mutated=m_b)) == "mutation"
    assert cmp(raised("builtins.ValueError", "x", mutated=m_a),
               raised("builtins.ValueError", "x", mutated=m_b)) == "mutation"


def test_gen_payload_terminal_matters():
    def gen(items, terminal):
        return ("gen", "builtins.generator", (items, terminal))
    items = [("int", "builtins.int", 1)]
    assert nf_equal(gen(items, ("stop",)), gen(items, ("stop",)), float_tol=None)
    assert not nf_equal(gen(items, ("stop",)), gen(items, ("raise", "builtins.ValueError")),
                        float_tol=None)
    assert not nf_equal(gen(items, ("stop",)), gen(items + [("int", "builtins.int", 2)],
                                                   ("stop",)), float_tol=None)


def test_scalars_compare_by_payload():
    assert nf_equal(("str", "builtins.str", "a"), ("str", "builtins.str", "a"), float_tol=None)
    assert not nf_equal(("str", "builtins.str", "a"), ("str", "builtins.str", "b"), float_tol=None)
    assert nf_equal(("bytes", "builtins.bytes", b"x"), ("bytes", "builtins.bytes", b"x"),
                    float_tol=None)
    assert not nf_equal(("none", "NoneType", None), ("str", "builtins.str", ""), float_tol=None)
    assert not nf_equal(("bool", "builtins.bool", True), ("bool", "builtins.bool", False),
                        float_tol=None)
    assert nf_equal(("opaque", "builtins.module", "<mod>"), ("opaque", "builtins.module", "<mod>"),
                    float_tol=None)


def exc_node(qualname, args):
    return ("exc", qualname, (qualname, list(args)))


def test_exc_node_compares_qualname_and_args():
    a = exc_node("builtins.ValueError", [("str", "builtins.str", "boom"),
                                         ("int", "builtins.int", 1)])
    b = exc_node("builtins.ValueError", [("str", "builtins.str", "boom"),
                                         ("int", "builtins.int", 1)])
    c = exc_node("builtins.ValueError", [("str", "builtins.str", "boom"),
                                         ("int", "builtins.int", 2)])
    d = exc_node("builtins.TypeError", [("str", "builtins.str", "boom"),
                                        ("int", "builtins.int", 1)])
    assert nf_equal(a, b, float_tol=None)
    assert not nf_equal(a, c, float_tol=None)
    assert not nf_equal(a, d, float_tol=None)
    assert not nf_equal(a, exc_node("builtins.ValueError",
                                    [("str", "builtins.str", "boom")]), float_tol=None)
    assert not nf_equal(a, exc_node("builtins.ValueError",
                                    [("str", "builtins.str", "boom"),
                                     ("int", "builtins.int", 1),
                                     ("int", "builtins.int", 2)]), float_tol=None)
    assert nf_equal(exc_node("builtins.ValueError", []), exc_node("builtins.ValueError", []),
                    float_tol=None)
    assert not nf_equal(exc_node("builtins.ValueError", []),
                        exc_node("builtins.TypeError", []), float_tol=None)


def test_exc_node_args_use_nested_nf_rules():
    nan = float("nan")
    f = lambda v: ("float", "builtins.float", v)
    assert nf_equal(exc_node("builtins.ValueError", [f(nan)]),
                    exc_node("builtins.ValueError", [f(nan)]), float_tol=None)
    assert not nf_equal(exc_node("builtins.ValueError", [f(-0.0)]),
                        exc_node("builtins.ValueError", [f(0.0)]), float_tol=None)
    assert nf_equal(exc_node("builtins.ValueError", [f(-0.0)]),
                    exc_node("builtins.ValueError", [f(0.0)]), float_tol=1e-9)
    inner_a = exc_node("builtins.ValueError", [("int", "builtins.int", 1)])
    inner_b = exc_node("builtins.ValueError", [("int", "builtins.int", 2)])
    assert not nf_equal(("list", "builtins.list", [inner_a]),
                        ("list", "builtins.list", [inner_b]), float_tol=None)
    assert cmp(ret(inner_a, tag="exc", typename="builtins.ValueError"),
               ret(inner_b, tag="exc", typename="builtins.ValueError")) == "value"
    assert cmp(raised("builtins.ValueError", mutated=inner_a),
               raised("builtins.ValueError", mutated=inner_b)) == "mutation"


def obj_node(typename, attrs):
    return ("obj", typename, list(attrs))


def test_obj_node_compares_attr_names_and_values():
    a = obj_node("app.Point", [("x", ("int", "builtins.int", 1)),
                               ("y", ("int", "builtins.int", 2))])
    b = obj_node("app.Point", [("x", ("int", "builtins.int", 1)),
                               ("y", ("int", "builtins.int", 2))])
    assert nf_equal(a, b, float_tol=None)
    assert not nf_equal(a, obj_node("app.Point", [("x", ("int", "builtins.int", 1)),
                                                  ("z", ("int", "builtins.int", 2))]),
                        float_tol=None)
    assert not nf_equal(a, obj_node("app.Point", [("x", ("int", "builtins.int", 1)),
                                                  ("y", ("int", "builtins.int", 3))]),
                        float_tol=None)
    assert not nf_equal(a, obj_node("app.Point", [("y", ("int", "builtins.int", 2)),
                                                  ("x", ("int", "builtins.int", 1))]),
                        float_tol=None)
    assert not nf_equal(a, obj_node("app.Point", [("x", ("int", "builtins.int", 1))]),
                        float_tol=None)
    assert cmp(ret(1, mutated=a), ret(1, mutated=b)) is None
    assert cmp(ret(1, mutated=a),
               ret(1, mutated=obj_node("app.Point", [("x", ("int", "builtins.int", 9)),
                                                     ("y", ("int", "builtins.int", 2))]))) == "mutation"


def test_obj_node_children_use_nested_nf_rules():
    nan = float("nan")
    f = lambda v: ("float", "builtins.float", v)
    a = obj_node("app.Point", [("x", f(nan)), ("y", f(1.0))])
    b = obj_node("app.Point", [("x", f(nan)), ("y", f(1.00001))])
    assert nf_equal(a, b, float_tol=None) is False
    assert nf_equal(a, b, float_tol=1e-3) is True
    c = obj_node("app.Point", [("x", f(-0.0))])
    d = obj_node("app.Point", [("x", f(0.0))])
    assert not nf_equal(c, d, float_tol=None)
    assert nf_equal(c, d, float_tol=1e-9)


def test_complex_nan_and_negative_zero_parts():
    c = lambda r, i: ("complex", "builtins.complex", (r, i))
    nan = float("nan")
    assert nf_equal(c(nan, 1.0), c(nan, 1.0), float_tol=None)
    assert nf_equal(c(1.0, nan), c(1.0, nan), float_tol=None)
    assert nf_equal(c(nan, nan), c(nan, nan), float_tol=None)
    assert not nf_equal(c(nan, 1.0), c(1.0, 1.0), float_tol=None)
    assert not nf_equal(c(nan, 1.0), c(nan, 2.0), float_tol=None)
    assert not nf_equal(c(-0.0, 0.0), c(0.0, 0.0), float_tol=None)
    assert not nf_equal(c(0.0, -0.0), c(0.0, 0.0), float_tol=None)
    assert nf_equal(c(-0.0, 0.0), c(0.0, 0.0), float_tol=1e-9)
    assert nf_equal(c(1.0, 2.0), c(1.00001, 2.00001), float_tol=1e-3)
    assert cmp(ret((nan, 1.0), tag="complex", typename="builtins.complex"),
               ret((nan, 1.0), tag="complex", typename="builtins.complex")) is None
    assert cmp(ret((-0.0, 0.0), tag="complex", typename="builtins.complex"),
               ret((0.0, 0.0), tag="complex", typename="builtins.complex")) == "value"

"""Input strategies from the base signature. See docs/CONTRACTS.md section 5.

The base source is parsed with ``ast`` only; target code is never imported.
"""
from __future__ import annotations

import ast
import builtins
import collections.abc
import datetime as _datetime
import inspect
import ipaddress
import itertools
import math
import operator
import time
import types
import typing
import uuid
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Any, Callable

from hypothesis import strategies as st
from hypothesis.strategies import SearchStrategy

from seam_diff.model import FunctionPair, Strategy


class StrategyError(ValueError):
    pass


class _Omit:
    def __repr__(self) -> str:
        return "OMIT"


OMIT = _Omit()


def _top_level_def(tree: ast.Module, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """A method's FunctionPair source holds only its def, so `Class.method` resolves to that def."""
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == name:
            return stmt
    return None


@dataclass(frozen=True)
class CallArgs:
    args: tuple
    kwargs: dict


@dataclass(frozen=True)
class StrategyPlan:
    info: Strategy

    def hypothesis(self) -> SearchStrategy[CallArgs]:
        builder = getattr(self, "_builder", None)
        if builder is None:
            raise StrategyError("StrategyPlan was not built by build_plan")
        return builder()


@dataclass(frozen=True)
class NoStrategy:
    detail: str


# --- override expression validation -----------------------------------------

_ST_ALLOWED = frozenset({
    "integers", "floats", "text", "characters", "binary", "booleans", "none", "just",
    "sampled_from", "one_of", "lists", "tuples", "sets", "frozensets", "dictionaries",
    "fixed_dictionaries", "builds", "from_regex", "dates", "times", "datetimes",
    "timedeltas", "decimals", "fractions", "complex_numbers", "uuids", "emails",
    "ip_addresses", "recursive", "deferred", "nothing", "permutations",
    "from_type",
})

_MAX_HYP_SIZE = 1000
_MAX_PERMUTATIONS = 1000
_SIZE_PARAMS = {
    "binary": ("min_size", "max_size"),
    "text": ("min_size", "max_size"),
    "lists": ("min_size", "max_size"),
    "sets": ("min_size", "max_size"),
    "frozensets": ("min_size", "max_size"),
    "dictionaries": ("min_size", "max_size"),
    "recursive": ("max_leaves",),
}


def _wrap_size_function(func: Callable[..., Any], names: tuple[str, ...]) -> Callable[..., Any]:
    try:
        sig: inspect.Signature | None = inspect.signature(func)
    except (TypeError, ValueError):
        sig = None

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if sig is not None:
            try:
                bound = sig.bind_partial(*args, **kwargs)
            except TypeError:
                return func(*args, **kwargs)
            for name in names:
                if name not in bound.arguments:
                    continue
                value = bound.arguments[name]
                if (isinstance(value, (int, float)) and not isinstance(value, bool)
                        and value > _MAX_HYP_SIZE):
                    raise StrategyError(f"{name} exceeds {_MAX_HYP_SIZE}")
        return func(*args, **kwargs)

    wrapper.__name__ = getattr(func, "__name__", "strategy")
    wrapper.__qualname__ = getattr(func, "__qualname__", wrapper.__name__)
    wrapper.__doc__ = getattr(func, "__doc__", None)
    return wrapper


_MAX_DECIMAL_EXPONENT = 4096
_MAX_DECIMAL_DIGITS = 4096
_MAX_PLACES = 1000


def _check_decimal_bound(value: Any) -> None:
    if isinstance(value, Fraction):
        _check_fraction_bound(value)
        return
    try:
        bound = Decimal(str(value))
    except Exception as exc:
        raise StrategyError(f"invalid decimal bound: {exc}") from exc
    if not bound.is_finite():
        raise StrategyError("decimal bound must be finite")
    if abs(bound.adjusted()) > _MAX_DECIMAL_EXPONENT:
        raise StrategyError("decimal bound exponent is too large")
    if len(bound.as_tuple().digits) > _MAX_DECIMAL_DIGITS:
        raise StrategyError("decimal bound has too many digits")


def _check_fraction_bound(value: Any) -> None:
    if isinstance(value, Fraction):
        frac = value
    else:
        if isinstance(value, (str, Decimal)):
            try:
                dec = Decimal(value.strip() if isinstance(value, str) else value)
            except Exception:
                dec = None
            if dec is not None:
                if not dec.is_finite():
                    raise StrategyError("fraction bound must be finite")
                if abs(dec.adjusted()) > _MAX_DECIMAL_EXPONENT:
                    raise StrategyError("fraction bound exponent is too large")
                if len(dec.as_tuple().digits) > _MAX_DECIMAL_DIGITS:
                    raise StrategyError("fraction bound has too many digits")
        try:
            frac = Fraction(value)
        except Exception as exc:
            raise StrategyError(f"invalid fraction bound: {exc}") from exc
    if max(frac.numerator.bit_length(), frac.denominator.bit_length()) > _MAX_INT_BITS:
        raise StrategyError(f"fraction bound exceeds {_MAX_INT_BITS} bits")


def _wrap_decimal_builder(func: Callable[..., Any]) -> Callable[..., Any]:
    try:
        sig: inspect.Signature | None = inspect.signature(func)
    except (TypeError, ValueError):
        sig = None

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if sig is not None:
            try:
                bound = sig.bind_partial(*args, **kwargs)
            except TypeError:
                return func(*args, **kwargs)
            params = bound.arguments
            for name in ("min_value", "max_value"):
                value = params.get(name)
                if value is not None:
                    _check_decimal_bound(value)
            places = params.get("places")
            if places is not None:
                if not isinstance(places, int) or isinstance(places, bool) or places < 0:
                    raise StrategyError("places must be a non-negative integer")
                if places > _MAX_PLACES:
                    raise StrategyError(f"places exceeds {_MAX_PLACES}")
        return func(*args, **kwargs)

    wrapper.__name__ = getattr(func, "__name__", "decimals")
    wrapper.__qualname__ = getattr(func, "__qualname__", wrapper.__name__)
    wrapper.__doc__ = getattr(func, "__doc__", None)
    return wrapper


def _wrap_fraction_builder(func: Callable[..., Any]) -> Callable[..., Any]:
    try:
        sig: inspect.Signature | None = inspect.signature(func)
    except (TypeError, ValueError):
        sig = None

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if sig is not None:
            try:
                bound = sig.bind_partial(*args, **kwargs)
            except TypeError:
                return func(*args, **kwargs)
            params = bound.arguments
            for name in ("min_value", "max_value"):
                value = params.get(name)
                if value is not None:
                    _check_fraction_bound(value)
            max_denominator = params.get("max_denominator")
            if max_denominator is not None:
                if (not isinstance(max_denominator, int)
                        or isinstance(max_denominator, bool) or max_denominator < 0):
                    raise StrategyError("max_denominator must be a non-negative integer")
                if max_denominator.bit_length() > _MAX_INT_BITS:
                    raise StrategyError(f"max_denominator exceeds {_MAX_INT_BITS} bits")
        return func(*args, **kwargs)

    wrapper.__name__ = getattr(func, "__name__", "fractions")
    wrapper.__qualname__ = getattr(func, "__qualname__", wrapper.__name__)
    wrapper.__doc__ = getattr(func, "__doc__", None)
    return wrapper


_ITERATOR_TYPES = (types.GeneratorType, collections.abc.Iterator)


def _reject_iterators(value: Any) -> None:
    if isinstance(value, _ITERATOR_TYPES):
        raise StrategyError("iterator values are not allowed in strategies")
    if isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            _reject_iterators(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            _reject_iterators(key)
            _reject_iterators(item)


_PLAIN_DATA_TYPES = (
    type(None), bool, int, float, complex, str, bytes, bytearray, range,
    Decimal, Fraction, _datetime.date, _datetime.time, _datetime.datetime, _datetime.timedelta,
    uuid.UUID, ipaddress.IPv4Address, ipaddress.IPv6Address,
)
_DICT_VIEW_TYPES = (type({}.keys()), type({}.values()), type({}.items()))
_PLAIN_DATA_MSG = "strategy values must be plain data"
_SET_ELEMENTS_MSG = "set elements must be plain data and not NaN"


def _check_plain_data(value: Any) -> None:
    """Every strategy value must be plain data: an object with identity-dependent state
    (a callable, iterator, strategy, type, ...) makes draws depend on object identity."""
    if isinstance(value, _PLAIN_DATA_TYPES):
        return
    if isinstance(value, (list, tuple, set, frozenset, _DICT_VIEW_TYPES)):
        for item in value:
            _check_plain_data(item)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _check_plain_data(key)
            _check_plain_data(item)
        return
    raise StrategyError(_PLAIN_DATA_MSG)


def _check_hashed_element(value: Any) -> None:
    """An element observed in a set must hash by value: plain data recursively, with no
    NaN float and no complex with a NaN part at any depth."""
    if isinstance(value, float):
        if math.isnan(value):
            raise StrategyError(_SET_ELEMENTS_MSG)
        return
    if isinstance(value, complex):
        if math.isnan(value.real) or math.isnan(value.imag):
            raise StrategyError(_SET_ELEMENTS_MSG)
        return
    if isinstance(value, _PLAIN_DATA_TYPES):
        return
    if isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            _check_hashed_element(item)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _check_hashed_element(key)
            _check_hashed_element(item)
        return
    raise StrategyError(_SET_ELEMENTS_MSG)


def _check_set_walk(value: Any) -> None:
    if isinstance(value, (set, frozenset)):
        for item in value:
            _check_hashed_element(item)


def _check_set(value: Any) -> Any:
    """A set/frozenset constructed by sandbox code may only hold value-hashed plain data."""
    try:
        _check_set_walk(value)
    except RecursionError as exc:
        raise StrategyError("result is too deeply nested") from exc
    return value


def _observable_set_walk(value: Any) -> None:
    if isinstance(value, (set, frozenset)):
        for item in value:
            _check_hashed_element(item)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _observable_set_walk(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            _observable_set_walk(key)
            _observable_set_walk(item)
    elif isinstance(value, _DICT_VIEW_TYPES):
        for item in value:
            _observable_set_walk(item)


def _check_observable_sets(value: Any) -> Any:
    """Reject any set/frozenset observable by sandbox code that holds identity-hashed data."""
    try:
        _observable_set_walk(value)
    except RecursionError as exc:
        raise StrategyError("result is too deeply nested") from exc
    return value


def _check_plain_text(value: Any) -> None:
    """Text conversion sees plain data only: any other object formats a memory address
    into the text, which makes draws depend on object identity, not the choice sequence."""
    try:
        _plain_text_walk(value)
    except RecursionError as exc:
        raise StrategyError("text value is too deeply nested") from exc


def _plain_text_walk(value: Any) -> None:
    if isinstance(value, _PLAIN_DATA_TYPES):
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _plain_text_walk(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            _plain_text_walk(key)
            _plain_text_walk(item)
    elif isinstance(value, (set, frozenset, _DICT_VIEW_TYPES)):
        for item in value:
            _plain_text_walk(item)
    else:
        raise StrategyError("only plain data can be turned into text")


def _text_value(value: Any) -> Any:
    _check_plain_text(value)
    return value


def _wrap_permutations(func: Callable[..., Any]) -> Callable[..., Any]:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        values = args[0] if args else kwargs.get("values")
        materialized = None
        if values is not None:
            try:
                length = len(values)
            except TypeError:
                values = builtins.list(itertools.islice(iter(values), _MAX_PERMUTATIONS + 1))
                materialized = values
                length = len(values)
                if args:
                    args = (values, *args[1:])
                else:
                    kwargs["values"] = values
            if length > _MAX_PERMUTATIONS:
                raise StrategyError(f"permutations input exceeds {_MAX_PERMUTATIONS} elements")
            try:
                _reject_iterators(values)
            except RecursionError as exc:
                raise StrategyError("permutations input is too deeply nested") from exc
        result = func(*args, **kwargs)
        if materialized is not None:
            try:
                result._seam_permutation_values = materialized
            except (AttributeError, TypeError):
                pass
        return result

    wrapper.__name__ = getattr(func, "__name__", "permutations")
    wrapper.__qualname__ = getattr(func, "__qualname__", wrapper.__name__)
    wrapper.__doc__ = getattr(func, "__doc__", None)
    return wrapper


def _wrap_no_iterator_builder(name: str, func: Callable[..., Any]) -> Callable[..., Any]:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            for value in args:
                _reject_iterators(value)
            for value in kwargs.values():
                _reject_iterators(value)
        except RecursionError as exc:
            raise StrategyError("strategy argument is too deeply nested") from exc
        return func(*args, **kwargs)

    wrapper.__name__ = getattr(func, "__name__", name)
    wrapper.__qualname__ = getattr(func, "__qualname__", wrapper.__name__)
    wrapper.__doc__ = getattr(func, "__doc__", None)
    return wrapper


_WRAPPER_TO_TYPE: dict[Any, type] = {}


@dataclass(frozen=True, slots=True)
class _TypeRef:
    origin: Any
    args: Any

    def __or__(self, other: Any) -> "_UnionRef":
        return _union_ref(self, other)

    def __ror__(self, other: Any) -> "_UnionRef":
        return _union_ref(other, self)


@dataclass(frozen=True, slots=True)
class _UnionRef:
    items: tuple[Any, ...]

    def __or__(self, other: Any) -> "_UnionRef":
        return _union_ref(self, other)

    def __ror__(self, other: Any) -> "_UnionRef":
        return _union_ref(other, self)


def _union_member_ok(value: Any) -> bool:
    return value is None or isinstance(value, (_BuiltinWrapper, _TypeRef, _UnionRef, type))


def _union_ref(left: Any, right: Any) -> _UnionRef:
    items: list[Any] = []
    for part in (left, right):
        if not _union_member_ok(part):
            raise StrategyError(f"unsupported union member: {type(part).__name__}")
        if isinstance(part, _UnionRef):
            items.extend(part.items)
        else:
            items.append(part)
    return _UnionRef(tuple(items))


def _map_union_ref(items: tuple[Any, ...]) -> Any:
    mapped = tuple(_map_type_arg(item) for item in items)
    if not mapped:
        raise StrategyError("empty union type")
    try:
        result = mapped[0]
        for item in mapped[1:]:
            result = operator.or_(result, item)
    except TypeError:
        try:
            return typing.Union[mapped]
        except TypeError as exc:
            raise StrategyError(f"invalid union type: {exc}") from exc
    return result


def _map_type_arg(value: Any) -> Any:
    if isinstance(value, _TypeRef):
        origin = _map_type_arg(value.origin)
        args = _map_type_arg(value.args)
        if not isinstance(origin, type):
            raise StrategyError("type reference origin is not a type")
        try:
            return origin[args]
        except TypeError as exc:
            raise StrategyError(f"invalid type reference: {exc}") from exc
    if isinstance(value, _UnionRef):
        return _map_union_ref(value.items)
    if isinstance(value, tuple):
        return tuple(_map_type_arg(item) for item in value)
    try:
        real = _WRAPPER_TO_TYPE.get(value)
    except TypeError:
        return value
    return value if real is None else real


def _wrap_from_type(func: Callable[..., Any]) -> Callable[..., Any]:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if args:
            args = (_map_type_arg(args[0]), *args[1:])
        if "thing" in kwargs:
            kwargs = {**kwargs, "thing": _map_type_arg(kwargs["thing"])}
        return func(*args, **kwargs)

    wrapper.__name__ = getattr(func, "__name__", "from_type")
    wrapper.__qualname__ = getattr(func, "__qualname__", wrapper.__name__)
    wrapper.__doc__ = getattr(func, "__doc__", None)
    return wrapper


def _st_entry(name: str) -> Any:
    func = getattr(st, name)
    if name == "permutations":
        return _wrap_permutations(func)
    if name == "decimals":
        func = _wrap_decimal_builder(func)
    elif name == "fractions":
        func = _wrap_fraction_builder(func)
    elif name in _SIZE_PARAMS:
        func = _wrap_size_function(func, _SIZE_PARAMS[name])
    elif name == "from_type":
        func = _wrap_from_type(func)
    return _wrap_no_iterator_builder(name, func)


_ST_NAMESPACE = types.SimpleNamespace(**{
    name: _st_entry(name) for name in sorted(_ST_ALLOWED)
})

_SAFE_METHOD_TYPES = (
    str, bytes, int, float, list, tuple, dict, set, frozenset,
    _datetime.date, _datetime.time, _datetime.datetime, _datetime.timedelta,
)
_SAFE_METHOD_EXCLUDED = frozenset({
    "format", "format_map", "today", "now", "utcnow", "fromtimestamp", "utcfromtimestamp",
    "astimezone", "timestamp", "strftime", "strptime", "ctime",
    "to_bytes", "ljust", "rjust", "center", "zfill", "expandtabs", "translate",
})
_MUTATING_METHODS = frozenset({
    "append", "extend", "insert", "pop", "remove", "clear", "sort", "reverse",
    "update", "setdefault", "popitem",
    "add", "discard",
    "intersection_update", "difference_update", "symmetric_difference_update",
})
SAFE_METHODS = frozenset(
    name
    for cls in _SAFE_METHOD_TYPES
    for name in dir(cls)
    if not name.startswith("_")
    and name not in _SAFE_METHOD_EXCLUDED
    and name not in _MUTATING_METHODS
    and callable(getattr(cls, name, None))
)
_STRATEGY_METHODS = frozenset({"map", "filter", "flatmap"})

_MAX_EXPR_LEN = 2000
_MAX_NODES = 500
_MAX_FORMAT_SPEC = 10
_MAX_FORMAT_WIDTH = 1000
_MAX_BUILTIN_SIZE = 10000
_MAX_SEQ_LEN = 10000
_MAX_INT_BITS = 4096
_MAX_TOTAL_WEIGHT = 100000

_ALLOWED_NODES: tuple[type, ...] = (
    ast.Expression, ast.Constant, ast.Name, ast.Attribute, ast.Call, ast.keyword,
    ast.Lambda, ast.arguments, ast.arg,
    ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.comprehension,
    ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.List, ast.Tuple, ast.Set, ast.Dict,
    ast.IfExp, ast.Subscript, ast.Slice, ast.JoinedStr, ast.FormattedValue,
    ast.Load, ast.Store,
)

_BIN_OPS: tuple[type, ...] = (
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
    ast.BitOr, ast.BitAnd, ast.BitXor,
)
_UNARY_OPS: tuple[type, ...] = (ast.USub, ast.UAdd, ast.Invert, ast.Not)
_BOOL_OPS: tuple[type, ...] = (ast.And, ast.Or)
_CMP_OPS: tuple[type, ...] = (
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
    ast.Is, ast.IsNot, ast.In, ast.NotIn,
)

_WHITELISTED_BUILTINS = (
    "int", "float", "str", "bool", "bytes", "list", "tuple", "dict", "set",
    "frozenset", "len", "abs", "min", "max", "sorted", "range", "chr", "ord",
)
_ALLOWED_NAMES = frozenset(_WHITELISTED_BUILTINS) | {
    "st", "date", "time", "datetime", "timedelta",
}


def _target_names(node: ast.expr) -> list[str]:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, (ast.Tuple, ast.List)):
        out: list[str] = []
        for elt in node.elts:
            out.extend(_target_names(elt))
        return out
    raise StrategyError("comprehension target must be a name or tuple/list of names")


def _is_st_expr(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id == "st"
    if isinstance(node, ast.Attribute):
        return _is_st_expr(node.value)
    if isinstance(node, ast.Call):
        return _is_st_expr(node.func)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _is_st_expr(node.left) or _is_st_expr(node.right)
    if isinstance(node, ast.IfExp):
        return _is_st_expr(node.body) or _is_st_expr(node.orelse)
    return False


def _builtin_subscript(node: ast.Subscript, bound: frozenset[str]) -> str | None:
    if (isinstance(node.value, ast.Name)
            and node.value.id in _WHITELISTED_BUILTINS
            and node.value.id not in bound):
        return node.value.id
    return None


def _check_format_spec(spec: ast.AST) -> None:
    if not isinstance(spec, ast.JoinedStr):
        raise StrategyError("f-string format spec must be a constant string")
    parts: list[str] = []
    for part in spec.values:
        if not isinstance(part, ast.Constant) or not isinstance(part.value, str):
            raise StrategyError("f-string format spec must be a constant string")
        parts.append(part.value)
    text = "".join(parts)
    if len(text) > _MAX_FORMAT_SPEC:
        raise StrategyError("f-string format spec is too long")
    i = 0
    while i < len(text):
        if text[i].isdigit():
            j = i
            while j < len(text) and text[j].isdigit():
                j += 1
            if int(text[i:j]) > _MAX_FORMAT_WIDTH:
                raise StrategyError("f-string format width is too large")
            i = j
        else:
            i += 1


def _validate(node: ast.AST, bound: frozenset[str], *, called: bool = False,
              lambda_ok: bool = False, in_comp: bool = False,
              st_type_arg: bool = False) -> None:
    if not isinstance(node, _ALLOWED_NODES):
        raise StrategyError(f"disallowed syntax: {type(node).__name__}")
    if isinstance(node, ast.Constant):
        value = node.value
        if (isinstance(value, int) and not isinstance(value, bool)
                and value.bit_length() > _MAX_INT_BITS):
            raise StrategyError("integer constant is too large")
        return
    if isinstance(node, ast.Name):
        if node.id.startswith("_") and node.id != "_":
            raise StrategyError(f"name {node.id!r} is not allowed")
        if node.id not in bound and node.id not in _ALLOWED_NAMES:
            raise StrategyError(f"name {node.id!r} is not allowed")
        return
    if isinstance(node, ast.Attribute):
        if node.attr.startswith("_"):
            raise StrategyError(f"attribute {node.attr!r} is not allowed")
        if isinstance(node.value, ast.Subscript) and _builtin_subscript(node.value, bound) is not None:
            raise StrategyError("attribute access on a builtin subscript is not allowed")
        if isinstance(node.value, ast.Name) and node.value.id == "st":
            if node.attr not in _ST_ALLOWED:
                raise StrategyError(f"attribute {node.attr!r} is not available on st")
            if not called:
                raise StrategyError(f"st.{node.attr} must be called")
            return
        if _is_st_expr(node.value):
            if node.attr not in _STRATEGY_METHODS:
                raise StrategyError(f"attribute {node.attr!r} is not available on a strategy")
            if not called:
                raise StrategyError(f"strategy method {node.attr!r} must be called")
            _validate(node.value, bound, in_comp=in_comp)
            return
        if (isinstance(node.value, ast.Name)
                and node.value.id in _WHITELISTED_BUILTINS
                and node.value.id not in bound):
            raise StrategyError(
                f"attribute {node.attr!r} is not allowed on builtin {node.value.id!r}"
            )
        if node.attr not in SAFE_METHODS:
            raise StrategyError(f"attribute {node.attr!r} is not allowed")
        if not called:
            raise StrategyError(f"method {node.attr!r} must be called")
        _validate(node.value, bound, in_comp=in_comp)
        return
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Lambda):
            raise StrategyError("immediately invoked lambdas are not allowed")
        if isinstance(node.func, ast.Name) and node.func.id in bound:
            raise StrategyError(f"calling bound name {node.func.id!r} is not allowed")
        if (isinstance(node.func, ast.Subscript)
                and _builtin_subscript(node.func, bound) is not None):
            raise StrategyError("calling a builtin subscript is not allowed")
        is_st_call = (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "st"
        )
        _validate(node.func, bound, called=True, in_comp=in_comp)
        for arg in node.args:
            _validate(arg, bound, lambda_ok=True, in_comp=in_comp, st_type_arg=is_st_call)
        for kw in node.keywords:
            if kw.arg is None:
                raise StrategyError("keyword unpacking is not allowed")
            _validate(kw.value, bound, lambda_ok=True, in_comp=in_comp, st_type_arg=is_st_call)
        return
    if isinstance(node, ast.IfExp):
        _validate(node.test, bound, in_comp=in_comp)
        _validate(node.body, bound, in_comp=in_comp)
        _validate(node.orelse, bound, in_comp=in_comp)
        return
    if isinstance(node, ast.Subscript):
        if _builtin_subscript(node, bound) is not None:
            if not st_type_arg:
                raise StrategyError(
                    f"builtin subscript {node.value.id!r} is only allowed as an argument to an st.* call"
                )
            _validate(node.value, bound, in_comp=in_comp)
            _validate(node.slice, bound, in_comp=in_comp, st_type_arg=True)
            return
        _validate(node.value, bound, in_comp=in_comp)
        _validate(node.slice, bound, in_comp=in_comp)
        return
    if isinstance(node, ast.Slice):
        for part in (node.lower, node.upper, node.step):
            if part is not None:
                _validate(part, bound, in_comp=in_comp)
        return
    if isinstance(node, ast.JoinedStr):
        for value in node.values:
            _validate(value, bound, in_comp=in_comp)
        return
    if isinstance(node, ast.FormattedValue):
        _validate(node.value, bound, in_comp=in_comp)
        if node.format_spec is not None:
            _check_format_spec(node.format_spec)
        return
    if isinstance(node, ast.Lambda):
        if not lambda_ok:
            raise StrategyError("lambda is only allowed as a call argument")
        inner = set(bound)
        params = list(node.args.posonlyargs + node.args.args + node.args.kwonlyargs)
        if node.args.vararg is not None:
            params.append(node.args.vararg)
        if node.args.kwarg is not None:
            params.append(node.args.kwarg)
        for arg in params:
            if arg.arg.startswith("_") and arg.arg != "_":
                raise StrategyError(f"lambda parameter {arg.arg!r} is not allowed")
            inner.add(arg.arg)
        if node.args.defaults or any(default is not None for default in node.args.kw_defaults):
            raise StrategyError("lambda default values are not allowed")
        _validate(node.body, frozenset(inner), in_comp=in_comp)
        return
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
        if in_comp:
            raise StrategyError("comprehensions cannot be nested")
        if len(node.generators) != 1:
            raise StrategyError("comprehensions may have only one for clause")
        inner = set(bound)
        for gen in node.generators:
            if gen.is_async:
                raise StrategyError("async comprehensions are not allowed")
            _validate(gen.iter, frozenset(inner), in_comp=True)
            names = _target_names(gen.target)
            if len(set(names)) != len(names):
                raise StrategyError("comprehension target names must be unique")
            for name in names:
                if name.startswith("_") and name != "_":
                    raise StrategyError(f"comprehension target {name!r} is not allowed")
            inner.update(names)
            for cond in gen.ifs:
                _validate(cond, frozenset(inner), in_comp=True)
        if isinstance(node, ast.DictComp):
            _validate(node.key, frozenset(inner), in_comp=True)
            _validate(node.value, frozenset(inner), in_comp=True)
        else:
            _validate(node.elt, frozenset(inner), in_comp=True)
        return
    if isinstance(node, ast.Compare):
        if not all(isinstance(op, _CMP_OPS) for op in node.ops):
            raise StrategyError("comparison operator is not allowed")
        _validate(node.left, bound, in_comp=in_comp)
        for comp in node.comparators:
            _validate(comp, bound, in_comp=in_comp)
        return
    if isinstance(node, ast.BoolOp):
        if not isinstance(node.op, _BOOL_OPS):
            raise StrategyError("boolean operator is not allowed")
        for value in node.values:
            _validate(value, bound, in_comp=in_comp)
        return
    if isinstance(node, ast.BinOp):
        if not isinstance(node.op, _BIN_OPS):
            raise StrategyError(f"operator {type(node.op).__name__} is not allowed")
        if not isinstance(node.op, ast.BitOr) and (_is_st_expr(node.left) or _is_st_expr(node.right)):
            raise StrategyError("arithmetic on strategies is not allowed")
        child_type_arg = st_type_arg and isinstance(node.op, ast.BitOr)
        _validate(node.left, bound, in_comp=in_comp, st_type_arg=child_type_arg)
        _validate(node.right, bound, in_comp=in_comp, st_type_arg=child_type_arg)
        return
    if isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, _UNARY_OPS):
            raise StrategyError(f"operator {type(node.op).__name__} is not allowed")
        _validate(node.operand, bound, in_comp=in_comp)
        return
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        for elt in node.elts:
            _validate(elt, bound, in_comp=in_comp, st_type_arg=st_type_arg)
        return
    if isinstance(node, ast.Dict):
        for k in node.keys:
            if k is not None:
                _validate(k, bound, in_comp=in_comp)
        for v in node.values:
            _validate(v, bound, in_comp=in_comp)
        return
    raise StrategyError(f"disallowed syntax: {type(node).__name__}")


def validate_expr(expr: str) -> None:
    """Check an override expression against the whitelist before any eval."""
    if len(expr) > _MAX_EXPR_LEN:
        raise StrategyError(f"expression is too long (limit {_MAX_EXPR_LEN} characters)")
    try:
        tree = ast.parse(expr, mode="eval")
    except (SyntaxError, RecursionError, MemoryError, ValueError) as exc:
        raise StrategyError(f"invalid expression: {exc}") from exc
    node_count = 0
    for _ in ast.walk(tree):
        node_count += 1
        if node_count > _MAX_NODES:
            raise StrategyError(f"expression has too many syntax nodes (limit {_MAX_NODES})")
    try:
        _validate(tree.body, frozenset())
    except (RecursionError, MemoryError) as exc:
        raise StrategyError(f"expression is too deeply nested: {type(exc).__name__}") from exc


def _bounded_range(*args: Any) -> range:
    if not 1 <= len(args) <= 3:
        raise TypeError(f"range expected 1 to 3 arguments, got {len(args)}")
    value = builtins.range(*args)
    if len(value) > _MAX_BUILTIN_SIZE:
        raise StrategyError(f"range length exceeds {_MAX_BUILTIN_SIZE}")
    return value


def _bounded_bytes(*args: Any, **kwargs: Any) -> bytes:
    if kwargs:
        raise StrategyError("bytes() does not accept keyword arguments")
    if len(args) > 3:
        raise StrategyError("bytes() takes at most 3 arguments")
    if not args:
        return builtins.bytes()
    source = args[0]
    if len(args) == 1:
        if isinstance(source, int) and not isinstance(source, bool):
            if source < 0:
                return builtins.bytes(source)
            if source > _MAX_BUILTIN_SIZE:
                raise StrategyError(f"bytes size exceeds {_MAX_BUILTIN_SIZE}")
            return builtins.bytes(source)
        if isinstance(source, (str, bytes, bytearray)):
            if len(source) > _MAX_BUILTIN_SIZE:
                raise StrategyError(f"bytes length exceeds {_MAX_BUILTIN_SIZE}")
            return builtins.bytes(source)
        try:
            iterator = iter(source)
        except TypeError:
            return builtins.bytes(source)
        items = builtins.list(itertools.islice(iterator, _MAX_BUILTIN_SIZE + 1))
        if len(items) > _MAX_BUILTIN_SIZE:
            raise StrategyError(f"bytes length exceeds {_MAX_BUILTIN_SIZE}")
        return builtins.bytes(items)
    if isinstance(source, (str, bytes, bytearray)) and len(source) > _MAX_BUILTIN_SIZE:
        raise StrategyError(f"bytes length exceeds {_MAX_BUILTIN_SIZE}")
    data = builtins.bytes(*args)
    if len(data) > _MAX_BUILTIN_SIZE:
        raise StrategyError(f"bytes length exceeds {_MAX_BUILTIN_SIZE}")
    return data


_BINOP_FUNCS: dict[str, Callable[[Any, Any], Any]] = {
    "Add": operator.add,
    "Sub": operator.sub,
    "Mult": operator.mul,
    "Div": operator.truediv,
    "FloorDiv": operator.floordiv,
    "Mod": operator.mod,
    "Pow": operator.pow,
    "BitOr": operator.or_,
    "BitAnd": operator.and_,
    "BitXor": operator.xor,
}


def _rational_bits(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value.bit_length()
    if isinstance(value, Fraction):
        return max(value.numerator.bit_length(), value.denominator.bit_length())
    return None


def _check_decimal(value: Any) -> None:
    if not isinstance(value, Decimal) or not value.is_finite():
        return
    parts = value.as_tuple()
    exponent = parts.exponent
    if len(parts.digits) > _MAX_INT_BITS or (
        isinstance(exponent, int) and abs(exponent) > _MAX_INT_BITS
    ):
        raise StrategyError("decimal result is too large")


def _check_value(value: Any) -> Any:
    try:
        _check_plain_data(value)
    except RecursionError as exc:
        raise StrategyError("result is too deeply nested") from exc
    if isinstance(value, (str, bytes, bytearray, list, tuple, set, frozenset, dict, _DICT_VIEW_TYPES)):
        if len(value) > _MAX_SEQ_LEN:
            raise StrategyError(f"result length exceeds {_MAX_SEQ_LEN}")
    elif isinstance(value, int) and not isinstance(value, bool):
        if value.bit_length() > _MAX_INT_BITS:
            raise StrategyError(f"integer result exceeds {_MAX_INT_BITS} bits")
        return value
    elif isinstance(value, Fraction):
        bits = _rational_bits(value)
        if bits is not None and bits > _MAX_INT_BITS:
            raise StrategyError(f"fraction result exceeds {_MAX_INT_BITS} bits")
        return value
    else:
        _check_decimal(value)
        return value
    try:
        _value_weight(value, _MAX_TOTAL_WEIGHT)
    except RecursionError as exc:
        raise StrategyError("result is too deeply nested") from exc
    return value


def _value_weight(value: Any, budget: int) -> int:
    if budget < 0:
        raise StrategyError("result is too large")
    if isinstance(value, _ITERATOR_TYPES):
        raise StrategyError(_PLAIN_DATA_MSG)
    if isinstance(value, (str, bytes, bytearray)):
        if len(value) > _MAX_SEQ_LEN or len(value) > budget:
            raise StrategyError("result is too large")
        return len(value)
    if isinstance(value, int) and not isinstance(value, bool):
        if value.bit_length() > _MAX_INT_BITS:
            raise StrategyError(f"integer result exceeds {_MAX_INT_BITS} bits")
        return 1
    if isinstance(value, Fraction):
        bits = _rational_bits(value)
        if bits is not None and bits > _MAX_INT_BITS:
            raise StrategyError(f"fraction result exceeds {_MAX_INT_BITS} bits")
        return 1
    if isinstance(value, Decimal):
        _check_decimal(value)
        return 1
    if isinstance(value, (list, tuple, set, frozenset, _DICT_VIEW_TYPES)):
        if len(value) > _MAX_SEQ_LEN or len(value) > budget:
            raise StrategyError("result is too large")
        total = len(value)
        for item in value:
            total += _value_weight(item, budget - total)
            if total > budget:
                raise StrategyError("result is too large")
        return total
    if isinstance(value, dict):
        if len(value) > _MAX_SEQ_LEN or len(value) > budget:
            raise StrategyError("result is too large")
        total = len(value)
        for key, item in value.items():
            total += _value_weight(key, budget - total)
            if total > budget:
                raise StrategyError("result is too large")
            total += _value_weight(item, budget - total)
            if total > budget:
                raise StrategyError("result is too large")
        return total
    if isinstance(value, _PLAIN_DATA_TYPES):
        return 1
    raise StrategyError(_PLAIN_DATA_MSG)


_SKIP = object()


def _target_shape(node: ast.expr) -> tuple[Any, list[str]]:
    if isinstance(node, ast.Name):
        return None, [node.id]
    if isinstance(node, (ast.Tuple, ast.List)):
        shapes: list[Any] = []
        names: list[str] = []
        for elt in node.elts:
            shape, sub_names = _target_shape(elt)
            shapes.append(shape)
            names.extend(sub_names)
        return tuple(shapes), names
    raise StrategyError("comprehension target must be a name or tuple/list of names")


def _unpack_shape(shape: tuple[Any, ...], item: Any, out: list[Any]) -> None:
    iterator = iter(item)
    for sub in shape:
        try:
            value = next(iterator)
        except StopIteration as exc:
            raise ValueError("not enough values to unpack") from exc
        if sub is None:
            out.append(value)
        else:
            _unpack_shape(sub, value, out)
    try:
        next(iterator)
    except StopIteration:
        return
    raise ValueError("too many values to unpack")


def _call_comp(shape: Any, item: Any, fn: Callable[..., Any]) -> Any:
    if shape is None:
        return fn(item)
    values: list[Any] = []
    _unpack_shape(shape, item, values)
    return fn(*values)


def _comp(kind: str, iterable: Any, shape: Any, fn: Callable[..., Any]) -> Any:
    _check_observable_sets(iterable)

    def _items():
        count = 0
        total = 0
        for item in iterable:
            _Guarded._charge()
            value = _call_comp(shape, item, fn)
            if value is _SKIP:
                continue
            count += 1
            if count > _MAX_SEQ_LEN:
                raise StrategyError("result length exceeds the limit")
            weight = _value_weight(value, _MAX_TOTAL_WEIGHT - total)
            total += weight
            yield value

    if kind == "gen":
        def _generator():
            yield from _items()

        return _generator()
    if kind == "dict":
        result: dict[Any, Any] = {}
        for key, value in _items():
            result[key] = value
        return _check_value(result)
    if kind == "set":
        result_set = set()
        for value in _items():
            result_set.add(value)
        return _check_set(_check_value(result_set))
    result_list: list[Any] = []
    for value in _items():
        result_list.append(value)
    return _check_value(result_list)


def _precheck_mult(left: Any, right: Any) -> None:
    seq_types = (str, bytes, bytearray, list, tuple)
    if isinstance(left, seq_types) and isinstance(right, int) and not isinstance(right, bool):
        if right > 0 and len(left) * right > _MAX_SEQ_LEN:
            raise StrategyError("multiplication result is too large")
        return
    if isinstance(right, seq_types) and isinstance(left, int) and not isinstance(left, bool):
        if left > 0 and len(right) * left > _MAX_SEQ_LEN:
            raise StrategyError("multiplication result is too large")
        return
    if (isinstance(left, int) and not isinstance(left, bool)
            and isinstance(right, int) and not isinstance(right, bool)):
        if left.bit_length() + right.bit_length() > _MAX_INT_BITS:
            raise StrategyError(f"integer result exceeds {_MAX_INT_BITS} bits")
        return
    if isinstance(left, Fraction) or isinstance(right, Fraction):
        left_bits = _rational_bits(left)
        right_bits = _rational_bits(right)
        if left_bits is not None and right_bits is not None:
            if left_bits + right_bits > _MAX_INT_BITS:
                raise StrategyError(f"fraction result exceeds {_MAX_INT_BITS} bits")


def _precheck_pow(left: Any, right: Any) -> None:
    if isinstance(left, bool):
        return
    if isinstance(left, int):
        if not isinstance(right, int) or isinstance(right, bool) or right < 0:
            raise StrategyError("integer power needs a non-negative integer exponent")
        if abs(left) > 1 and left.bit_length() * right > _MAX_INT_BITS:
            raise StrategyError(f"integer result exceeds {_MAX_INT_BITS} bits")
        return
    if isinstance(left, Fraction):
        if not isinstance(right, int) or isinstance(right, bool):
            raise StrategyError("fraction power needs an integer exponent")
        bits = max(left.numerator.bit_length(), left.denominator.bit_length())
        if bits * abs(right) > _MAX_INT_BITS:
            raise StrategyError(f"fraction result exceeds {_MAX_INT_BITS} bits")
        return
    if isinstance(left, Decimal):
        if not isinstance(right, int) or isinstance(right, bool) or abs(right) > 64:
            raise StrategyError("decimal power needs a small integer exponent")
        if not left.is_finite():
            return
        if abs(left.adjusted() * right) > _MAX_INT_BITS:
            raise StrategyError("decimal result is too large")
        if len(left.as_tuple().digits) * abs(right) > _MAX_INT_BITS:
            raise StrategyError("decimal result is too large")
        return
    if isinstance(left, complex) and isinstance(right, int) and not isinstance(right, bool):
        if abs(right) > _MAX_INT_BITS:
            raise StrategyError("complex power exponent is too large")


def _precheck_replace(obj: Any, args: list[Any], kwargs: dict[str, Any]) -> None:
    old = args[0] if len(args) > 0 else kwargs.get("old")
    new = args[1] if len(args) > 1 else kwargs.get("new")
    count = args[2] if len(args) > 2 else kwargs.get("count", -1)
    if not isinstance(old, (str, bytes)) or not isinstance(new, (str, bytes)):
        return
    if len(obj) > _MAX_SEQ_LEN:
        raise StrategyError("replace input is too large")
    try:
        occurrences = obj.count(old)
    except TypeError:
        return
    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
        occurrences = min(occurrences, count)
    growth = len(obj) + occurrences * max(0, len(new) - len(old))
    if growth > _MAX_SEQ_LEN:
        raise StrategyError("replace result is too large")


def _precheck_join(obj: Any, args: list[Any]) -> list[Any]:
    if not args:
        return args
    try:
        iterator = iter(args[0])
    except TypeError:
        return args
    sep_len = len(obj)
    items: list[Any] = []
    total = 0
    for item in iterator:
        if len(items) >= _MAX_SEQ_LEN:
            raise StrategyError("join input is too long")
        try:
            item_len = len(item)
        except TypeError as exc:
            raise StrategyError("join items must be sized") from exc
        total += item_len + (sep_len if items else 0)
        if total > _MAX_SEQ_LEN:
            raise StrategyError("join result is too large")
        items.append(item)
    return [items, *args[1:]]


def _binop(op: str, left: Any, right: Any) -> Any:
    _Guarded._charge()
    _check_observable_sets(left)
    _check_observable_sets(right)
    if op == "BitOr" and (isinstance(left, SearchStrategy) or isinstance(right, SearchStrategy)):
        result = left | right
        if isinstance(result, SearchStrategy):
            left_min, left_max = _meta(left)
            right_min, right_max = _meta(right)
            return _guard(result, min(left_min, right_min), max(left_max, right_max))
        return result
    func = _BINOP_FUNCS.get(op)
    if func is None:
        raise StrategyError(f"operator {op!r} is not allowed")
    if op == "Mult":
        _precheck_mult(left, right)
    elif op == "Pow":
        _precheck_pow(left, right)
    elif op == "Mod" and isinstance(left, (str, bytes, bytearray)):
        raise StrategyError("percent formatting of text is not allowed; use f-strings")
    if op == "Pow" and isinstance(left, float):
        try:
            result = func(left, right)
        except OverflowError:
            odd = isinstance(right, int) and right % 2 == 1
            result = -math.inf if left < 0 and odd else math.inf
        except ZeroDivisionError:
            result = math.inf
    else:
        result = func(left, right)
    if isinstance(result, _UnionRef):
        return result
    return _check_set(_check_value(result))


def _method(obj: Any, name: str, args: list[Any], kwargs: dict[str, Any]) -> Any:
    if not isinstance(name, str) or name.startswith("_"):
        raise StrategyError("method name is not allowed")
    _check_observable_sets(obj)
    for arg in args:
        _check_observable_sets(arg)
    for value in kwargs.values():
        _check_observable_sets(value)
    if name == "filter":
        def _make_checked(condition: Callable[..., Any]) -> Callable[..., Any]:
            def _checked(value: Any, _condition: Callable[..., Any] = condition) -> Any:
                global _FILTER_DEPTH
                _FILTER_DEPTH += 1
                try:
                    _Guarded._charge()
                    return _condition(value)
                finally:
                    _FILTER_DEPTH -= 1

            return _checked

        if args and callable(args[0]):
            args = [_make_checked(args[0]), *args[1:]]
        elif "condition" in kwargs and callable(kwargs["condition"]):
            kwargs = {**kwargs, "condition": _make_checked(kwargs["condition"])}
    if name == "replace" and isinstance(obj, (str, bytes, bytearray)):
        _precheck_replace(obj, args, kwargs)
    elif name == "join" and isinstance(obj, (str, bytes, bytearray)):
        args = _precheck_join(obj, args)
    result = getattr(obj, name)(*args, **kwargs)
    if isinstance(obj, (list, dict, set, bytearray)):
        _check_value(obj)
    if isinstance(result, SearchStrategy):
        _Guarded._charge(2)
        bounds = _bounds_for_strategy(obj, name, args, kwargs, result)
        if bounds is not None:
            return _guard(result, bounds[0], bounds[1])
        return _guard(result)
    result = _check_set(_check_value(result))
    _Guarded._charge(1 + _value_weight(result, _MAX_TOTAL_WEIGHT))
    return result


_DRAW_DEPTH = 0
_DRAW_BUDGET = _MAX_TOTAL_WEIGHT
_FILTER_DEPTH = 0
_EVAL_ACTIVE = False
_STATIC_MAX_WEIGHT = _MAX_SEQ_LEN


class _Guarded(SearchStrategy):
    _STEP_BUDGET = 20_000
    _WALL_SECONDS = 2.0
    _steps = 0
    _last_steps = 0
    _started = 0.0

    def __init__(
        self,
        inner: SearchStrategy,
        min_weight: float = 0,
        max_weight: float = math.inf,
    ) -> None:
        super().__init__()
        self.inner = inner
        self.min_weight = min_weight
        self.max_weight = max_weight

    @classmethod
    def _work_error(cls) -> StrategyError:
        if _FILTER_DEPTH > 0:
            return StrategyError("Unsatisfiable filter: rejected every candidate within the work budget")
        return StrategyError("strategy exceeded its work budget")

    @classmethod
    def _charge(cls, amount: int = 1) -> None:
        if _DRAW_DEPTH <= 0 and not _EVAL_ACTIVE:
            return
        cls._steps += amount
        if cls._steps > cls._STEP_BUDGET:
            raise cls._work_error()
        if cls._started and time.monotonic() - cls._started > cls._WALL_SECONDS:
            raise StrategyError("strategy too slow")

    def calc_is_empty(self, recur: Any) -> bool:
        return recur(self.inner)

    def calc_is_cacheable(self, recur: Any) -> bool:
        return recur(self.inner)

    def calc_has_reusable_values(self, recur: Any) -> bool:
        return recur(self.inner)

    def do_validate(self) -> None:
        self.inner.validate()

    def __repr__(self) -> str:
        return repr(self.inner)

    def do_draw(self, data: Any) -> Any:
        global _DRAW_DEPTH, _DRAW_BUDGET, _FILTER_DEPTH
        cls = _Guarded
        depth = _DRAW_DEPTH
        outermost = depth == 0
        if outermost:
            cls._steps = 0
            cls._last_steps = 0
            cls._started = time.monotonic()
            _DRAW_BUDGET = _MAX_TOTAL_WEIGHT
            _FILTER_DEPTH = 0
        _DRAW_DEPTH = depth + 1
        try:
            value = data.draw(self.inner)
            if outermost:
                value = _check_value(value)
                weight = _value_weight(value, _MAX_TOTAL_WEIGHT)
            else:
                remaining = _DRAW_BUDGET
                weight = _value_weight(value, remaining)
                _DRAW_BUDGET = remaining - weight
            cls._charge(1 + weight)
            if outermost:
                cls._last_steps = cls._steps
            return value
        finally:
            _DRAW_DEPTH = depth
            if outermost:
                cls._started = 0.0
                _FILTER_DEPTH = 0


def _guard(
    strategy: SearchStrategy,
    min_weight: float = 0,
    max_weight: float = math.inf,
) -> SearchStrategy:
    if isinstance(strategy, _Guarded):
        return strategy
    if math.isfinite(max_weight) and max_weight > _STATIC_MAX_WEIGHT:
        raise StrategyError("strategy can produce values larger than the limit")
    if min_weight > _STATIC_MAX_WEIGHT:
        raise StrategyError("strategy forces values larger than the limit")
    return _Guarded(strategy, min_weight, max_weight)


def _meta(strategy: Any) -> tuple[float, float]:
    if isinstance(strategy, _Guarded):
        return strategy.min_weight, strategy.max_weight
    return 0, math.inf


def _tag_lambda(fn: Callable[..., Any], scale: int, add: int) -> Callable[..., Any]:
    try:
        fn._seam_growth = (scale, add)
    except (AttributeError, TypeError):
        pass
    return fn


def _check_lambda(fn: Callable[..., Any]) -> Callable[..., Any]:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        for value in args:
            _check_observable_sets(value)
        for value in kwargs.values():
            _check_observable_sets(value)
        return fn(*args, **kwargs)

    return wrapper


def _const_int(node: ast.AST) -> int | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value = _const_int(node.operand)
        return -value if value is not None else None
    return None


def _const_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _literal_weight(value: Any) -> int:
    if isinstance(value, (str, bytes, bytearray)):
        return len(value)
    if isinstance(value, (list, tuple, set, frozenset)):
        return len(value) + sum(_literal_weight(item) for item in value)
    if isinstance(value, dict):
        return len(value) + sum(
            _literal_weight(key) + _literal_weight(item) for key, item in value.items()
        )
    return 1


def _range_len_const(node: ast.AST) -> int | None:
    if not isinstance(node, ast.Call):
        return None
    if not isinstance(node.func, ast.Name) or node.func.id != "range":
        return None
    if node.keywords:
        return None
    values = [_const_int(arg) for arg in node.args]
    if any(value is None for value in values):
        return None
    try:
        return len(builtins.range(*values))
    except (TypeError, ValueError, OverflowError):
        return None


def _growth_expr(expr: ast.AST, param: str) -> tuple[int, int]:
    if isinstance(expr, ast.Name) and expr.id == param:
        return 1, 0
    if isinstance(expr, ast.Constant):
        return 0, _literal_weight(expr.value)
    if isinstance(expr, ast.UnaryOp):
        if isinstance(expr.op, ast.Not):
            return 0, 1
        return _growth_expr(expr.operand, param)
    if isinstance(expr, ast.BoolOp):
        return 0, 1
    if isinstance(expr, ast.Compare):
        return 0, 1
    if isinstance(expr, ast.BinOp):
        left = _growth_expr(expr.left, param)
        right = _growth_expr(expr.right, param)
        if isinstance(expr.op, ast.Add):
            return left[0] + right[0], left[1] + right[1]
        if isinstance(expr.op, ast.Mult):
            left_const = _const_int(expr.left)
            right_const = _const_int(expr.right)
            if left_const is not None and left_const >= 0:
                return right[0] * left_const, right[1] * left_const
            if right_const is not None and right_const >= 0:
                return left[0] * right_const, left[1] * right_const
            if left[0] == 0:
                return right
            if right[0] == 0:
                return left
            return 1, 0
        if isinstance(expr.op, ast.Pow):
            return 1, 0
        return 1, 0
    if isinstance(expr, ast.JoinedStr):
        scale = 0
        add = 0
        for value in expr.values:
            if isinstance(value, ast.FormattedValue):
                sub_scale, sub_add = _growth_expr(value.value, param)
                scale += sub_scale
                add += sub_add
            elif isinstance(value, ast.Constant) and isinstance(value.value, str):
                add += len(value.value)
        return scale, add
    if isinstance(expr, ast.IfExp):
        left = _growth_expr(expr.body, param)
        right = _growth_expr(expr.orelse, param)
        return max(left[0], right[0]), max(left[1], right[1])
    if isinstance(expr, ast.Subscript):
        return _growth_expr(expr.value, param)
    if isinstance(expr, ast.GeneratorExp):
        if len(expr.generators) == 1:
            gen = expr.generators[0]
            count = _range_len_const(gen.iter)
            if count is not None and not gen.ifs:
                sub_scale, sub_add = _growth_expr(expr.elt, param)
                return sub_scale * count, sub_add * count
        return 1, 0
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        scale = 0
        add = len(expr.elts)
        for elt in expr.elts:
            sub_scale, sub_add = _growth_expr(elt, param)
            scale += sub_scale
            add += sub_add
        return scale, add
    if isinstance(expr, ast.Dict):
        scale = 0
        add = len(expr.keys)
        for key, value in zip(expr.keys, expr.values):
            if key is not None:
                sub_scale, sub_add = _growth_expr(key, param)
                scale += sub_scale
                add += sub_add
            sub_scale, sub_add = _growth_expr(value, param)
            scale += sub_scale
            add += sub_add
        return scale, add
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute):
        method = expr.func.attr
        if method == "join":
            if expr.args:
                scale, add = _growth_expr(expr.args[0], param)
                sep = _const_str(expr.func.value)
                factor = max(1, len(sep) + 1) if sep is not None else 2
                return scale * factor, add * factor
            return 1, 0
        receiver = _growth_expr(expr.func.value, param)
        if method in {
            "strip", "lstrip", "rstrip", "lower", "upper", "title", "capitalize",
            "swapcase", "casefold", "removeprefix", "removesuffix", "isoformat",
        }:
            return receiver
        if method == "replace":
            old = _const_str(expr.args[0]) if expr.args else None
            new = _const_str(expr.args[1]) if len(expr.args) > 1 else None
            if old is not None and new is not None:
                factor = max(1, len(new)) if old else 1 + len(new)
                return receiver[0] * factor, receiver[1] * factor
            return receiver
        if method == "encode":
            factor = 4
            if expr.args:
                encoding = _const_str(expr.args[0])
                if encoding is not None and encoding.lower().replace("_", "-") in {
                    "ascii", "latin-1", "latin1",
                }:
                    factor = 1
            return receiver[0] * factor, receiver[1] * factor
        if method == "hex":
            return receiver[0] * 2, receiver[1] * 2
        if method in {"ljust", "rjust", "center", "zfill", "expandtabs"}:
            width = _const_int(expr.args[0]) if expr.args else None
            if width is not None and width >= 0:
                return receiver[0], receiver[1] + width
            return receiver
        return 1, 0
    return 1, 0


def _lambda_growth(node: ast.Lambda) -> tuple[int, int]:
    args = node.args
    if (
        len(args.posonlyargs) + len(args.args) != 1
        or args.vararg is not None
        or args.kwonlyargs
        or args.kwarg is not None
        or args.defaults
        or args.kw_defaults
    ):
        return 1, 0
    param = (args.posonlyargs + args.args)[0].arg
    return _growth_expr(node.body, param)


_ST_SIGNATURES: dict[str, inspect.Signature | None] = {}


def _builder_params(name: str, args: list[Any], kwargs: dict[str, Any]) -> dict[str, Any] | None:
    """Bind a builder call against the real hypothesis signature so positional and
    keyword forms resolve to the same parameters."""
    if name not in _ST_SIGNATURES:
        try:
            _ST_SIGNATURES[name] = inspect.signature(getattr(st, name))
        except (AttributeError, TypeError, ValueError):
            _ST_SIGNATURES[name] = None
    sig = _ST_SIGNATURES[name]
    if sig is None:
        return None
    try:
        bound = sig.bind_partial(*args, **kwargs)
    except TypeError:
        return None
    bound.apply_defaults()
    return bound.arguments


def _bounds_for_strategy(
    obj: Any,
    name: str,
    args: list[Any],
    kwargs: dict[str, Any],
    result: Any = None,
) -> tuple[float, float] | None:
    if isinstance(obj, _Guarded):
        recv_min, recv_max = obj.min_weight, obj.max_weight
        if name == "map":
            growth = getattr(args[0], "_seam_growth", (1, 0)) if args else (1, 0)
            scale, add = growth
            if math.isinf(recv_max):
                return 0, math.inf
            result_max = recv_max * scale + add
            if recv_max == 1 and _STATIC_MAX_WEIGHT < result_max <= _MAX_TOTAL_WEIGHT:
                result_max = _STATIC_MAX_WEIGHT
            return 0, result_max
        if name == "filter":
            return recv_min, recv_max
        if name == "flatmap":
            return 0, math.inf
        return None
    if obj is not _ST_NAMESPACE:
        return None
    params = _builder_params(name, args, kwargs)
    if params is None:
        return 0, math.inf
    if name == "just":
        value = params.get("value")
        try:
            weight = _value_weight(value, _MAX_TOTAL_WEIGHT)
        except StrategyError:
            raise
        return weight, weight
    if name in {
        "integers", "floats", "booleans", "none", "dates", "times", "datetimes",
        "timedeltas", "decimals", "fractions", "complex_numbers", "uuids", "emails",
        "ip_addresses", "characters", "slices",
    }:
        return 1, 1
    if name == "permutations":
        values = getattr(result, "_seam_permutation_values", None)
        if values is None:
            values = params.get("values")
        try:
            items = builtins.list(values)
        except TypeError:
            return 0, math.inf
        weight = _value_weight(items, _MAX_TOTAL_WEIGHT)
        return weight, weight
    if name in {"binary", "text"}:
        min_size = params.get("min_size", 0)
        max_size = params.get("max_size")
        if not isinstance(min_size, int) or isinstance(min_size, bool) or min_size < 0:
            return 0, math.inf
        if max_size is None:
            max_w = math.inf
        elif isinstance(max_size, int) and not isinstance(max_size, bool) and max_size >= 0:
            max_w = max_size
        else:
            max_w = math.inf
        return min_size, max_w
    if name in {"lists", "sets", "frozensets"}:
        element = params.get("elements")
        elem_min, elem_max = _meta(element)
        min_size = params.get("min_size", 0)
        max_size = params.get("max_size")
        if not isinstance(min_size, int) or isinstance(min_size, bool) or min_size < 0:
            return 0, math.inf
        min_w = min_size + min_size * elem_min
        if max_size is None:
            max_w = math.inf
        elif isinstance(max_size, int) and not isinstance(max_size, bool) and max_size >= 0:
            max_w = math.inf if math.isinf(elem_max) else max_size + max_size * elem_max
        else:
            max_w = math.inf
        return min_w, max_w
    if name == "dictionaries":
        key = params.get("keys")
        value = params.get("values")
        key_min, key_max = _meta(key)
        val_min, val_max = _meta(value)
        min_size = params.get("min_size", 0)
        max_size = params.get("max_size")
        if not isinstance(min_size, int) or isinstance(min_size, bool) or min_size < 0:
            return 0, math.inf
        min_w = min_size * (1 + key_min + val_min)
        if max_size is None:
            max_w = math.inf
        elif isinstance(max_size, int) and not isinstance(max_size, bool) and max_size >= 0:
            max_w = math.inf if math.isinf(key_max) or math.isinf(val_max) else (
                max_size * (1 + key_max + val_max)
            )
        else:
            max_w = math.inf
        return min_w, max_w
    if name == "tuples":
        strategies = args
        if len(strategies) == 1 and isinstance(strategies[0], (list, tuple)):
            strategies = strategies[0]
        min_w = len(strategies)
        max_w = len(strategies)
        for strategy in strategies:
            elem_min, elem_max = _meta(strategy)
            min_w += elem_min
            max_w = math.inf if math.isinf(max_w) or math.isinf(elem_max) else max_w + elem_max
        return min_w, max_w
    if name == "one_of":
        strategies = list(args)
        if len(strategies) == 1 and isinstance(strategies[0], (list, tuple)):
            strategies = list(strategies[0])
        metas = [_meta(strategy) for strategy in strategies]
        if not metas:
            return 0, math.inf
        return min(m[0] for m in metas), max(m[1] for m in metas)
    if name == "fixed_dictionaries":
        mapping = params.get("mapping", {})
        optional = params.get("optional") or {}
        if not isinstance(mapping, dict) or not isinstance(optional, dict):
            return 0, math.inf
        count = len(mapping) + len(optional)
        min_w = count
        max_w = count
        for key, strategy in list(mapping.items()) + list(optional.items()):
            key_w = _literal_weight(key)
            elem_min, elem_max = _meta(strategy)
            min_w += key_w + elem_min
            max_w = math.inf if math.isinf(max_w) or math.isinf(elem_max) else max_w + key_w + elem_max
        return min_w, max_w
    if name == "sampled_from":
        elements = params.get("elements")
        weights: list[int] = []
        if isinstance(elements, (list, tuple, set, frozenset, range)):
            try:
                if len(elements) <= 1000:
                    weights = [_value_weight(item, _MAX_TOTAL_WEIGHT) for item in elements]
            except (TypeError, StrategyError):
                weights = []
        if weights:
            return min(weights), max(weights)
        return 1, 1
    if name == "recursive":
        base = params.get("base")
        base_min, base_max = _meta(base)
        max_leaves = params.get("max_leaves", 100)
        if not isinstance(max_leaves, int) or isinstance(max_leaves, bool) or max_leaves < 0:
            return base_min, math.inf
        if math.isinf(base_max):
            return base_min, math.inf
        return base_min, max_leaves * (base_max + 3)
    if name == "deferred":
        return 0, math.inf
    if name == "builds":
        return 0, math.inf
    return 0, math.inf


class _Transform(ast.NodeTransformer):
    def _wrap_check(self, node: ast.AST) -> ast.AST:
        call = ast.Call(
            func=ast.Name(id="_check_value", ctx=ast.Load()),
            args=[node],
            keywords=[],
        )
        return ast.copy_location(call, node)

    def visit_BinOp(self, node: ast.BinOp) -> ast.AST:
        node = self.generic_visit(node)
        call = ast.Call(
            func=ast.Name(id="_binop", ctx=ast.Load()),
            args=[ast.Constant(value=type(node.op).__name__), node.left, node.right],
            keywords=[],
        )
        return ast.copy_location(call, node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> ast.AST:
        values = []
        for value in node.values:
            if isinstance(value, ast.FormattedValue):
                inner = self.visit(value.value)
                checked = ast.copy_location(
                    ast.Call(
                        func=ast.Name(id="_text_value", ctx=ast.Load()),
                        args=[inner],
                        keywords=[],
                    ),
                    value.value,
                )
                values.append(ast.copy_location(
                    ast.FormattedValue(value=checked, conversion=value.conversion,
                                       format_spec=value.format_spec), value))
            else:
                values.append(self.visit(value))
        rebuilt = ast.JoinedStr(values=values)
        ast.copy_location(rebuilt, node)
        return self._wrap_check(rebuilt)

    def _shape_ast(self, shape: Any, node: ast.AST) -> ast.expr:
        if shape is None:
            return ast.copy_location(ast.Constant(value=None), node)
        return ast.copy_location(
            ast.Tuple(
                elts=[self._shape_ast(sub, node) for sub in shape],
                ctx=ast.Load(),
            ),
            node,
        )

    def _visit_comp(self, node: ast.AST, kind: str) -> ast.AST:
        gen = node.generators[0]
        iterable = self.visit(gen.iter)
        shape, names = _target_shape(gen.target)
        if isinstance(node, ast.DictComp):
            body: ast.expr = ast.Tuple(
                elts=[self.visit(node.key), self.visit(node.value)],
                ctx=ast.Load(),
            )
        else:
            body = self.visit(node.elt)
        if gen.ifs:
            tests = [self.visit(cond) for cond in gen.ifs]
            test: ast.expr = tests[0]
            if len(tests) > 1:
                test = ast.BoolOp(op=ast.And(), values=tests)
            body = ast.IfExp(
                test=test,
                body=body,
                orelse=ast.Name(id="_SKIP", ctx=ast.Load()),
            )
        lambda_args = ast.arguments(
            posonlyargs=[],
            args=[ast.arg(arg=name) for name in names],
            vararg=None,
            kwonlyargs=[],
            kw_defaults=[],
            kwarg=None,
            defaults=[],
        )
        lam = ast.Lambda(args=lambda_args, body=body)
        ast.copy_location(lam, node)
        call = ast.Call(
            func=ast.Name(id="_comp", ctx=ast.Load()),
            args=[
                ast.Constant(value=kind),
                iterable,
                self._shape_ast(shape, node),
                lam,
            ],
            keywords=[],
        )
        return ast.copy_location(call, node)

    def visit_Lambda(self, node: ast.Lambda) -> ast.AST:
        scale, add = _lambda_growth(node)
        node = self.generic_visit(node)
        checked = ast.Call(
            func=ast.Name(id="_check_lambda", ctx=ast.Load()),
            args=[node],
            keywords=[],
        )
        ast.copy_location(checked, node)
        call = ast.Call(
            func=ast.Name(id="_tag_lambda", ctx=ast.Load()),
            args=[checked, ast.Constant(value=scale), ast.Constant(value=add)],
            keywords=[],
        )
        return ast.copy_location(call, node)

    def visit_Set(self, node: ast.Set) -> ast.AST:
        node = self.generic_visit(node)
        call = ast.Call(
            func=ast.Name(id="_check_set", ctx=ast.Load()),
            args=[node],
            keywords=[],
        )
        return ast.copy_location(call, node)

    def visit_ListComp(self, node: ast.ListComp) -> ast.AST:
        return self._visit_comp(node, "list")

    def visit_SetComp(self, node: ast.SetComp) -> ast.AST:
        return self._visit_comp(node, "set")

    def visit_DictComp(self, node: ast.DictComp) -> ast.AST:
        return self._visit_comp(node, "dict")

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> ast.AST:
        return self._visit_comp(node, "gen")

    def visit_Call(self, node: ast.Call) -> ast.AST:
        if isinstance(node.func, ast.Attribute):
            receiver = self.visit(node.func.value)
            args = [self.visit(arg) for arg in node.args]
            keys = [ast.Constant(value=kw.arg) for kw in node.keywords]
            values = [self.visit(kw.value) for kw in node.keywords]
            kwargs = ast.Dict(keys=keys, values=values)
            call = ast.Call(
                func=ast.Name(id="_method", ctx=ast.Load()),
                args=[receiver, ast.Constant(value=node.func.attr),
                      ast.List(elts=args, ctx=ast.Load()), kwargs],
                keywords=[],
            )
            return ast.copy_location(call, node)
        if (isinstance(node.func, ast.Name)
                and node.func.id in _WHITELISTED_BUILTINS):
            args = [self.visit(arg) for arg in node.args]
            keys = [ast.Constant(value=kw.arg) for kw in node.keywords]
            values = [self.visit(kw.value) for kw in node.keywords]
            kwargs = ast.Dict(keys=keys, values=values)
            call = ast.Call(
                func=ast.Name(id="_builtin", ctx=ast.Load()),
                args=[ast.Constant(value=node.func.id),
                      ast.List(elts=args, ctx=ast.Load()), kwargs],
                keywords=[],
            )
            return ast.copy_location(call, node)
        return self.generic_visit(node)


_SAFE_BUILTINS: dict[str, Callable[..., Any]] = {
    name: getattr(builtins, name) for name in _WHITELISTED_BUILTINS
}
_SAFE_BUILTINS.update({"range": _bounded_range, "bytes": _bounded_bytes})


def _builtin(name: str, args: list[Any], kwargs: dict[str, Any]) -> Any:
    func = _SAFE_BUILTINS.get(name)
    if func is None:
        raise StrategyError(f"builtin {name!r} is not allowed")
    for value in args:
        _check_observable_sets(value)
    for value in kwargs.values():
        _check_observable_sets(value)
    if name == "str":
        for value in args:
            _check_plain_text(value)
        for value in kwargs.values():
            _check_plain_text(value)
    if name == "range":
        result = func(*args, **kwargs)
        _Guarded._charge(2)
        return result
    result = _check_value(func(*args, **kwargs))
    if name in ("set", "frozenset") or isinstance(result, (set, frozenset)):
        result = _check_set(result)
    _Guarded._charge(1 + _value_weight(result, _MAX_TOTAL_WEIGHT))
    return result


_EVAL_GLOBALS: dict[str, Any] = {
    "__builtins__": {},
    "st": _ST_NAMESPACE,
    "_binop": _binop,
    "_method": _method,
    "_check_value": _check_value,
    "_check_set": _check_set,
    "_check_lambda": _check_lambda,
    "_text_value": _text_value,
    "_builtin": _builtin,
    "_comp": _comp,
    "_SKIP": _SKIP,
    "_tag_lambda": _tag_lambda,
}


class _BuiltinWrapper:
    def __init__(self, name: str) -> None:
        self._name = name
        self.__name__ = name
        self.__qualname__ = name

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return _builtin(self._name, list(args), kwargs)

    def __getitem__(self, item: Any) -> Any:
        return _TypeRef(self, item)

    def __or__(self, other: Any) -> _UnionRef:
        return _union_ref(self, other)

    def __ror__(self, other: Any) -> _UnionRef:
        return _union_ref(other, self)

    def __repr__(self) -> str:
        return self._name


def _builtin_wrapper(name: str) -> Any:
    return _BuiltinWrapper(name)


for _name in _WHITELISTED_BUILTINS:
    _wrapper = _builtin_wrapper(_name)
    _EVAL_GLOBALS[_name] = _wrapper
    _real = getattr(builtins, _name)
    if isinstance(_real, type):
        _WRAPPER_TO_TYPE[_wrapper] = _real
_EVAL_GLOBALS.update({
    "date": _datetime.date,
    "time": _datetime.time,
    "datetime": _datetime.datetime,
    "timedelta": _datetime.timedelta,
})


def _eval_override(expr: str) -> SearchStrategy:
    global _EVAL_ACTIVE, _DRAW_BUDGET, _FILTER_DEPTH
    validate_expr(expr)
    tree = ast.parse(expr, mode="eval")
    tree = _Transform().visit(tree)
    ast.fix_missing_locations(tree)
    code = compile(tree, "<strategy>", "eval")
    cls = _Guarded
    previous_active = _EVAL_ACTIVE
    previous_steps = cls._steps
    previous_last = cls._last_steps
    previous_started = cls._started
    previous_filter = _FILTER_DEPTH
    previous_budget = _DRAW_BUDGET
    _EVAL_ACTIVE = True
    cls._steps = 0
    cls._last_steps = 0
    cls._started = time.monotonic()
    _FILTER_DEPTH = 0
    _DRAW_BUDGET = _MAX_TOTAL_WEIGHT
    try:
        result = eval(code, _EVAL_GLOBALS)  # noqa: S307 - the AST was checked against the whitelist
        cls._last_steps = cls._steps
    finally:
        _EVAL_ACTIVE = previous_active
        cls._steps = previous_steps
        cls._last_steps = previous_last
        cls._started = previous_started
        _FILTER_DEPTH = previous_filter
        _DRAW_BUDGET = previous_budget
    if isinstance(result, SearchStrategy):
        return _guard(result)
    return result


# --- annotation mapping ------------------------------------------------------

_MAX_COLLECTION = 20
_MAX_TEXT = 40


_FROM_TYPE_NAMES = {"int": int, "float": float, "bool": bool, "complex": complex}


_MAX_CONSTANTS = 64
_MAX_CONSTANT_MAGNITUDE = 2**63


@dataclass(frozen=True)
class Constants:
    """Literals from both versions of the function. Random draws rarely land on one exact value, so a
    boundary moved from `x < 80` to `x <= 80` would go unseen without them."""

    ints: tuple[int, ...] = ()
    floats: tuple[float, ...] = ()
    strs: tuple[str, ...] = ()


NO_CONSTANTS = Constants()


def _not_inputs(func: ast.AST) -> set[int]:
    """Ids of nodes inside docstrings and annotations: text that never meets an argument."""
    skip: set[int] = set()
    for node in ast.walk(func):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                skip.add(id(body[0].value))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns is not None:
            skip.update(id(n) for n in ast.walk(node.returns))
        if isinstance(node, ast.arg) and node.annotation is not None:
            skip.update(id(n) for n in ast.walk(node.annotation))
        if isinstance(node, ast.AnnAssign):
            skip.update(id(n) for n in ast.walk(node.annotation))
    return skip


def mine_constants(*funcs: ast.AST | None) -> Constants:
    ints: set[int] = set()
    floats: set[float] = set()
    strs: set[str] = set()
    for func in (f for f in funcs if f is not None):
        skip = _not_inputs(func)
        negated = {id(n.operand) for n in ast.walk(func)
                   if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub)}
        for node in ast.walk(func):
            if not isinstance(node, ast.Constant) or isinstance(node.value, bool) or id(node) in skip:
                continue
            value = node.value
            if isinstance(value, (int, float)):
                # Huge literals would overflow float() and bloat the strategy text in the receipt.
                if isinstance(value, float) and not math.isfinite(value) or abs(value) > _MAX_CONSTANT_MAGNITUDE:
                    continue
                value = -value if id(node) in negated else value
                floats.add(float(value))
                low, high = math.floor(value), math.ceil(value)
                ints.update((low - 1, low, high, high + 1))
            elif isinstance(value, str) and len(value) <= _MAX_TEXT:
                strs.add(value)
    floats.update(float(v) for v in ints)
    return Constants(
        ints=tuple(sorted(ints, key=lambda v: (abs(v), v))[:_MAX_CONSTANTS]),
        floats=tuple(sorted(floats, key=lambda v: (abs(v), v))[:_MAX_CONSTANTS]),
        strs=tuple(sorted(strs, key=lambda v: (len(v), v))[:_MAX_CONSTANTS]),
    )


def _with_constants(base: SearchStrategy, text: str, values: tuple) -> tuple[SearchStrategy, str]:
    if not values:
        return base, text
    return st.one_of(st.sampled_from(values), base), f"st.one_of(st.sampled_from({list(values)!r}), {text})"


def _scalar(name: str, consts: Constants = NO_CONSTANTS) -> tuple[SearchStrategy, str] | None:
    if name == "int":
        return _with_constants(st.from_type(int), "st.from_type(int)", consts.ints)
    if name == "float":
        return _with_constants(st.from_type(float), "st.from_type(float)", consts.floats)
    if name in _FROM_TYPE_NAMES:
        return st.from_type(_FROM_TYPE_NAMES[name]), f"st.from_type({name})"
    if name == "str":
        return _with_constants(st.text(max_size=_MAX_TEXT), f"st.text(max_size={_MAX_TEXT})", consts.strs)
    if name == "bytes":
        return st.binary(max_size=_MAX_TEXT), f"st.binary(max_size={_MAX_TEXT})"
    if name in ("None", "NoneType"):
        return st.none(), "st.none()"
    if name in ("Decimal", "decimal.Decimal"):
        return (
            st.decimals(min_value="-1000000", max_value="1000000", allow_nan=False, allow_infinity=False),
            "st.decimals(min_value='-1000000', max_value='1000000', allow_nan=False, allow_infinity=False)",
        )
    if name in ("Fraction", "fractions.Fraction"):
        return (
            st.fractions(min_value=-10000, max_value=10000, max_denominator=1000),
            "st.fractions(min_value=-10000, max_value=10000, max_denominator=1000)",
        )
    if name in ("date", "datetime.date"):
        return st.dates(), "st.dates()"
    if name in ("time", "datetime.time"):
        return st.times(), "st.times()"
    if name in ("datetime", "datetime.datetime"):
        return st.datetimes(), "st.datetimes()"
    if name in ("timedelta", "datetime.timedelta"):
        return st.timedeltas(), "st.timedeltas()"
    if name in ("UUID", "uuid.UUID"):
        return st.uuids(), "st.uuids()"
    if name == "bytearray":
        return st.binary(max_size=_MAX_TEXT).map(bytearray), f"st.binary(max_size={_MAX_TEXT}).map(bytearray)"
    return None


def _base_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        if isinstance(node.value, ast.Name) and node.value.id in ("typing", "t"):
            return node.attr
        if isinstance(node.value, ast.Name) and node.value.id in ("decimal", "fractions", "datetime", "uuid"):
            return f"{node.value.id}.{node.attr}"
    return None


def _subscript_elts(node: ast.Subscript) -> list[ast.expr] | None:
    sl = node.slice
    if isinstance(sl, ast.Tuple):
        return list(sl.elts)
    return [sl]


def _literal_value(node: ast.expr) -> tuple[bool, Any]:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        ok, inner = _literal_value(node.operand)
        if not ok or isinstance(inner, bool) or not isinstance(inner, (int, float)):
            return False, None
        return True, (-inner if isinstance(node.op, ast.USub) else +inner)
    if isinstance(node, ast.Constant):
        v = node.value
        if v is None or isinstance(v, (bool, int, float, str, bytes)):
            return True, v
    return False, None


def _ann_strategy(node: ast.expr, consts: Constants = NO_CONSTANTS) -> tuple[SearchStrategy, str] | None:
    if isinstance(node, ast.Constant):
        if node.value is None:
            return st.none(), "st.none()"
        if isinstance(node.value, str):
            try:
                inner = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return None
            return _ann_strategy(inner, consts)
        return None
    if isinstance(node, ast.Name):
        return _scalar(node.id, consts)
    if isinstance(node, ast.Attribute):
        return _scalar(_base_name(node) or "", consts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left = _ann_strategy(node.left, consts)
        right = _ann_strategy(node.right, consts)
        if left is None or right is None:
            return None
        return st.one_of(left[0], right[0]), f"st.one_of({left[1]}, {right[1]})"
    if isinstance(node, ast.Subscript):
        name = _base_name(node.value) or ""
        elts = _subscript_elts(node)
        if name in ("list", "List", "set", "Set", "frozenset", "FrozenSet"):
            if len(elts) != 1:
                return None
            inner = _ann_strategy(elts[0], consts)
            if inner is None:
                return None
            if name in ("list", "List"):
                return st.lists(inner[0], max_size=_MAX_COLLECTION), f"st.lists({inner[1]}, max_size={_MAX_COLLECTION})"
            if name in ("set", "Set"):
                return st.sets(inner[0], max_size=_MAX_COLLECTION), f"st.sets({inner[1]}, max_size={_MAX_COLLECTION})"
            return (st.frozensets(inner[0], max_size=_MAX_COLLECTION),
                    f"st.frozensets({inner[1]}, max_size={_MAX_COLLECTION})")
        if name in ("dict", "Dict"):
            if len(elts) != 2:
                return None
            key = _ann_strategy(elts[0], consts)
            value = _ann_strategy(elts[1], consts)
            if key is None or value is None:
                return None
            return (st.dictionaries(key[0], value[0], max_size=_MAX_COLLECTION),
                    f"st.dictionaries({key[1]}, {value[1]}, max_size={_MAX_COLLECTION})")
        if name in ("tuple", "Tuple"):
            if elts and isinstance(elts[-1], ast.Constant) and elts[-1].value is Ellipsis:
                if len(elts) != 2:
                    return None
                inner = _ann_strategy(elts[0], consts)
                if inner is None:
                    return None
                return (st.lists(inner[0], max_size=_MAX_COLLECTION).map(tuple),
                        f"st.lists({inner[1]}, max_size={_MAX_COLLECTION}).map(tuple)")
            parts = [_ann_strategy(e, consts) for e in elts]
            if any(p is None for p in parts):
                return None
            return st.tuples(*[p[0] for p in parts]), f"st.tuples({', '.join(p[1] for p in parts)})"
        if name == "Optional":
            if len(elts) != 1:
                return None
            inner = _ann_strategy(elts[0], consts)
            if inner is None:
                return None
            return st.one_of(inner[0], st.none()), f"st.one_of({inner[1]}, st.none())"
        if name == "Union":
            parts = [_ann_strategy(e, consts) for e in elts]
            if not parts or any(p is None for p in parts):
                return None
            return st.one_of(*[p[0] for p in parts]), f"st.one_of({', '.join(p[1] for p in parts)})"
        if name == "Literal":
            values = []
            for e in elts:
                ok, v = _literal_value(e)
                if not ok:
                    return None
                values.append(v)
            if not values:
                return None
            return st.sampled_from(values), f"st.sampled_from({values!r})"
        return None
    return None


# --- plan construction -------------------------------------------------------

def _find_function(tree: ast.Module, qualname: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    parts = qualname.split(".")
    scope: list[ast.stmt] = tree.body
    target: ast.AST | None = None
    for i, part in enumerate(parts):
        is_last = i + 1 == len(parts)
        found: ast.AST | None = None
        for stmt in scope:
            if is_last and isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == part:
                found = stmt
                break
            if not is_last and isinstance(stmt, ast.ClassDef) and stmt.name == part:
                found = stmt
                break
        if found is None:
            # A dedented method snippet has no enclosing class; a present class with no such method does.
            return _top_level_def(tree, parts[-1]) if i == 0 and len(parts) > 1 else None
        target = found
        scope = found.body if isinstance(found, ast.ClassDef) else []
    if isinstance(target, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return target
    return None


@dataclass(frozen=True)
class _Entry:
    name: str
    strategy: SearchStrategy
    text: str
    has_default: bool
    keyword_only: bool
    posonly: bool = False


def build_plan(pair: FunctionPair, overrides: dict[str, str]) -> StrategyPlan | NoStrategy:
    overrides = overrides or {}
    if not pair.old_src:
        return NoStrategy("no base source to read the signature from")
    try:
        tree = ast.parse(pair.old_src)
    except SyntaxError as exc:
        return NoStrategy(f"cannot parse base source: {exc}")
    func = _find_function(tree, pair.qualname)
    if func is None:
        return NoStrategy(f"{pair.qualname!r} not found in the base source")
    if isinstance(func, ast.AsyncFunctionDef):
        return NoStrategy("async functions are not supported")
    consts = mine_constants(func, _new_function(pair))
    sig = func.args
    positional = list(sig.posonlyargs) + list(sig.args)
    posonly_count = len(sig.posonlyargs)
    n_defaults = len(sig.defaults)
    entries: list[_Entry] = []
    overridden: list[str] = []
    for index, param in enumerate(positional):
        has_default = index >= len(positional) - n_defaults
        entry = _entry_for(param, overrides, overridden, consts, keyword_only=False,
                           has_default=has_default, posonly=index < posonly_count)
        if isinstance(entry, NoStrategy):
            return entry
        entries.append(entry)
    for param, default in zip(sig.kwonlyargs, sig.kw_defaults):
        entry = _entry_for(param, overrides, overridden, consts, keyword_only=True,
                           has_default=default is not None)
        if isinstance(entry, NoStrategy):
            return entry
        entries.append(entry)

    if entries and len(overridden) == len(entries):
        source = "override"
    elif overridden:
        source = "mixed"
    else:
        source = "from_type"
    info = Strategy(source=source, expr=", ".join(f"{e.name}={e.text}" for e in entries))
    plan = StrategyPlan(info=info)
    object.__setattr__(plan, "_builder", _builder(entries))
    return plan


def _new_function(pair: FunctionPair) -> ast.AST | None:
    if not pair.new_src:
        return None
    try:
        return _find_function(ast.parse(pair.new_src), pair.qualname)
    except SyntaxError:
        return None


def _entry_for(param: ast.arg, overrides: dict[str, str], overridden: list[str], consts: Constants,
               *, keyword_only: bool, has_default: bool = False,
               posonly: bool = False) -> _Entry | NoStrategy:
    if param.arg in overrides:
        expr = overrides[param.arg]
        try:
            strategy = _eval_override(expr)
        except StrategyError as exc:
            return NoStrategy(f"override for {param.arg!r}: {exc}")
        except Exception as exc:  # eval errors after AST validation
            return NoStrategy(f"override for {param.arg!r}: {exc}")
        if not isinstance(strategy, SearchStrategy):
            return NoStrategy(f"override for {param.arg!r} is not a strategy")
        overridden.append(param.arg)
        return _Entry(param.arg, strategy, expr, has_default, keyword_only, posonly)
    if param.annotation is None:
        return NoStrategy(f"parameter {param.arg!r} has no annotation and no override")
    resolved = _ann_strategy(param.annotation, consts)
    if resolved is None:
        return NoStrategy(f"annotation of parameter {param.arg!r} is not supported")
    strategy, text = resolved
    return _Entry(param.arg, strategy, text, has_default, keyword_only, posonly)


def _builder(entries: list[_Entry]) -> Callable[[], SearchStrategy[CallArgs]]:
    positional = [e for e in entries if not e.keyword_only]
    keyword_only = [e for e in entries if e.keyword_only]
    pos_specs = [(e.name, e.posonly) for e in positional]

    def _maybe_omit(entry: _Entry) -> SearchStrategy:
        if entry.has_default:
            return st.one_of(st.just(OMIT), entry.strategy)
        return entry.strategy

    pos_strategies = [_maybe_omit(e) for e in positional]
    kw_strategies = {e.name: _maybe_omit(e) for e in keyword_only}

    def _assemble(values: tuple) -> CallArgs:
        pos_values, kw_values = values
        args: list = []
        kwargs = {k: v for k, v in kw_values.items() if v is not OMIT}
        gap = False
        for (name, posonly), value in zip(pos_specs, pos_values):
            if value is OMIT:
                gap = True
            elif posonly:
                if not gap:
                    args.append(value)
            elif gap:
                kwargs[name] = value
            else:
                args.append(value)
        return CallArgs(tuple(args), kwargs)

    def build() -> SearchStrategy[CallArgs]:
        inner = st.tuples(st.tuples(*pos_strategies), st.fixed_dictionaries(kw_strategies))
        return inner.map(_assemble)

    return build

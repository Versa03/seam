"""Normalized form of values for cross-process comparison. Stdlib only. See docs/CONTRACTS.md section 2."""
from __future__ import annotations

import io
import types
from collections.abc import Iterator
from typing import Any

MAX_DEPTH = 50
MAX_ITEMS = 1000
MAX_OPAQUE_REPR = 200

_CALLABLE_TYPES = (
    type,
    types.FunctionType,
    types.BuiltinFunctionType,
    types.MethodType,
    types.BuiltinMethodType,
    types.MethodWrapperType,
    types.WrapperDescriptorType,
    types.MethodDescriptorType,
    types.ClassMethodDescriptorType,
)


def _typename(value: Any) -> str:
    try:
        t = type(value)
        return f"{t.__module__}.{t.__qualname__}"
    except KeyboardInterrupt:
        raise
    except BaseException:
        return "?"


def _safe_repr(value: Any) -> str:
    try:
        return repr(value)
    except KeyboardInterrupt:
        raise
    except BaseException:
        try:
            name = type(value).__name__
        except KeyboardInterrupt:
            raise
        except BaseException:
            name = "?"
        return f"<unreprable {name}>"


def _fallback_key(node: Any) -> str:
    try:
        tag, typename, payload = node
    except KeyboardInterrupt:
        raise
    except BaseException:
        return "?"
    if tag == "int":
        try:
            return f"('int', {typename!r}, {hex(int.__int__(payload))})"
        except KeyboardInterrupt:
            raise
        except BaseException:
            return f"('int', {typename!r}, ?)"
    if tag in ("list", "tuple", "set", "frozenset"):
        try:
            inner = ",".join(_sort_key(child) for child in payload)
        except KeyboardInterrupt:
            raise
        except BaseException:
            inner = "?"
        return f"({tag!r}, {typename!r}, [{inner}])"
    if tag == "dict":
        try:
            inner = ",".join(
                f"({_sort_key(k)},{_sort_key(v)})" for k, v in payload
            )
        except KeyboardInterrupt:
            raise
        except BaseException:
            inner = "?"
        return f"({tag!r}, {typename!r}, [{inner}])"
    if tag == "obj":
        try:
            inner = ",".join(
                f"({name!r},{_sort_key(v)})" for name, v in payload
            )
        except KeyboardInterrupt:
            raise
        except BaseException:
            inner = "?"
        return f"({tag!r}, {typename!r}, [{inner}])"
    if tag == "gen":
        try:
            items, terminal = payload
            inner = ",".join(_sort_key(child) for child in items)
            term = repr(terminal)
        except KeyboardInterrupt:
            raise
        except BaseException:
            inner = "?"
            term = "?"
        return f"({tag!r}, {typename!r}, ([{inner}], {term}))"
    if tag == "exc":
        try:
            qn, raw_args = payload
            inner = ",".join(_sort_key(a) for a in raw_args)
        except KeyboardInterrupt:
            raise
        except BaseException:
            qn, inner = "?", "?"
        return f"({tag!r}, {typename!r}, ({qn!r}, [{inner}]))"
    try:
        return f"({tag!r}, {typename!r}, {payload!r})"
    except KeyboardInterrupt:
        raise
    except BaseException:
        return f"({tag!r}, {typename!r}, ?)"


def _sort_key(node: Any) -> str:
    try:
        return repr(node)
    except KeyboardInterrupt:
        raise
    except BaseException:
        return _fallback_key(node)


def _callable_name(value: Any) -> str:
    target = value
    if isinstance(value, (types.MethodType, types.BuiltinMethodType)):
        target = getattr(value, "__func__", value)
    module = getattr(target, "__module__", None) or getattr(value, "__module__", None) or "builtins"
    qualname = (
        getattr(target, "__qualname__", None)
        or getattr(target, "__name__", None)
        or getattr(value, "__qualname__", None)
        or getattr(value, "__name__", None)
        or type(value).__qualname__
    )
    return f"{module}.{qualname}"


def _instance_dict(value: Any) -> dict[str, Any]:
    try:
        d = object.__getattribute__(value, "__dict__")
    except KeyboardInterrupt:
        raise
    except BaseException:
        return {}
    if isinstance(d, dict):
        return {k: v for k, v in d.items() if isinstance(k, str)}
    return {}


def _slot_attrs(value: Any) -> dict[str, Any]:
    attrs: dict[str, Any] = {}
    for cls in type(value).__mro__:
        slots = cls.__dict__.get("__slots__")
        if slots is None:
            continue
        if isinstance(slots, str):
            slots = (slots,)
        for name in slots:
            if not isinstance(name, str) or name in ("__dict__", "__weakref__"):
                continue
            attr = name
            if name.startswith("__") and not name.endswith("__"):
                attr = f"_{cls.__name__.lstrip('_')}{name}"
            try:
                attrs[attr] = object.__getattribute__(value, attr)
            except KeyboardInterrupt:
                raise
            except BaseException:
                continue
    return attrs


def _has_slots(t: type) -> bool:
    for cls in t.__mro__:
        slots = cls.__dict__.get("__slots__")
        if slots is not None:
            return True
    return False


def _is_obj(value: Any) -> bool:
    if isinstance(value, types.ModuleType) or isinstance(value, io.IOBase):
        return False
    try:
        d = object.__getattribute__(value, "__dict__")
    except KeyboardInterrupt:
        raise
    except BaseException:
        d = None
    if isinstance(d, dict):
        return True
    return _has_slots(type(value))


def _obj_attrs(value: Any) -> dict[str, Any]:
    attrs = _instance_dict(value)
    attrs.update(_slot_attrs(value))
    return attrs


def _norm(value: Any, depth: int, path: set[int]) -> Any:
    try:
        typename = _typename(value)
    except KeyboardInterrupt:
        raise
    except BaseException:
        typename = "?"
    try:
        return _norm_inner(value, typename, depth, path)
    except KeyboardInterrupt:
        raise
    except BaseException:
        return ("opaque", typename, _safe_repr(value)[:MAX_OPAQUE_REPR])


def _norm_inner(value: Any, typename: str, depth: int, path: set[int]) -> Any:
    if depth > MAX_DEPTH:
        return ("depth", typename, None)
    if value is None:
        return ("none", typename, None)
    if isinstance(value, bool):
        return ("bool", typename, bool(value))
    if isinstance(value, int):
        return ("int", typename, value if type(value) is int else int.__int__(value))
    if isinstance(value, float):
        return ("float", typename, value if type(value) is float else float.__float__(value))
    if isinstance(value, complex):
        real = complex.real.__get__(value)
        imag = complex.imag.__get__(value)
        return ("complex", typename, (float.__float__(real), float.__float__(imag)))
    if isinstance(value, str):
        return ("str", typename, value if type(value) is str else str.__str__(value))
    if isinstance(value, (bytes, bytearray)):
        return ("bytes", typename, value if type(value) is bytes else bytes(memoryview(value)))
    if isinstance(value, BaseException):
        if id(value) in path:
            return ("cycle", typename, None)
        path.add(id(value))
        try:
            raw_args = BaseException.args.__get__(value)
            args_nf = [_norm(arg, depth + 1, path) for arg in raw_args]
        finally:
            path.discard(id(value))
        return ("exc", typename, (typename, args_nf))
    if isinstance(value, _CALLABLE_TYPES):
        return ("callable", typename, _callable_name(value))
    if isinstance(value, (list, tuple)):
        if id(value) in path:
            return ("cycle", typename, None)
        path.add(id(value))
        try:
            if isinstance(value, list):
                children = [_norm(child, depth + 1, path) for child in list.__iter__(value)]
                return ("list", typename, children)
            children = [_norm(child, depth + 1, path) for child in tuple.__iter__(value)]
            return ("tuple", typename, children)
        finally:
            path.discard(id(value))
    if isinstance(value, dict):
        if id(value) in path:
            return ("cycle", typename, None)
        path.add(id(value))
        try:
            pairs = [
                (_norm(k, depth + 1, path), _norm(v, depth + 1, path))
                for k, v in dict.items(value)
            ]
        finally:
            path.discard(id(value))
        pairs.sort(key=lambda pair: (_sort_key(pair[0]), _sort_key(pair[1])))
        return ("dict", typename, pairs)
    if isinstance(value, (set, frozenset)):
        if id(value) in path:
            return ("cycle", typename, None)
        path.add(id(value))
        try:
            if isinstance(value, set):
                children = [_norm(child, depth + 1, path) for child in set.__iter__(value)]
                tag = "set"
            else:
                children = [_norm(child, depth + 1, path) for child in frozenset.__iter__(value)]
                tag = "frozenset"
        finally:
            path.discard(id(value))
        children.sort(key=_sort_key)
        return (tag, typename, children)
    if isinstance(value, io.IOBase):
        return ("opaque", typename, _safe_repr(value)[:MAX_OPAQUE_REPR])
    if isinstance(value, (types.GeneratorType, Iterator)):
        if id(value) in path:
            return ("cycle", typename, None)
        path.add(id(value))
        items: list[Any] = []
        terminal: tuple[Any, ...] = ("truncated",)
        try:
            while len(items) < MAX_ITEMS:
                try:
                    item = next(value)
                except StopIteration:
                    terminal = ("stop",)
                    break
                except BaseException as exc:
                    terminal = ("raise", _typename(exc))
                    break
                items.append(_norm(item, depth + 1, path))
        finally:
            path.discard(id(value))
        return ("gen", typename, (items, terminal))
    if _is_obj(value):
        if id(value) in path:
            return ("cycle", typename, None)
        path.add(id(value))
        try:
            attrs = _obj_attrs(value)
            payload = [
                (name, _norm(attr_value, depth + 1, path))
                for name, attr_value in sorted(attrs.items(), key=lambda kv: kv[0])
            ]
        finally:
            path.discard(id(value))
        return ("obj", typename, payload)
    return ("opaque", typename, _safe_repr(value)[:MAX_OPAQUE_REPR])


def normalize(value: Any) -> Any:
    return _norm(value, 0, set())

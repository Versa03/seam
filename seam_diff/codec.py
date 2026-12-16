"""Deterministic JSON-safe encoding and repr for generated inputs.

Inputs come from Hypothesis and are builtin values. `encode` makes them storable in receipt.json so
`seam repro` can replay them. `canon_repr` is a repr that does not depend on PYTHONHASHSEED (set and
frozenset elements are sorted by their own canonical repr), so receipts are byte-identical across runs.
"""
from __future__ import annotations

import math
from typing import Any


class CodecError(ValueError):
    pass


def _float_token(x: float) -> str:
    if math.isnan(x):
        return "nan"
    if math.isinf(x):
        return "inf" if x > 0 else "-inf"
    return repr(x)


def encode(value: Any, _active: frozenset[int] = frozenset()) -> Any:
    t = type(value)
    if t in (list, tuple, set, frozenset, dict):
        if id(value) in _active:
            raise CodecError("cyclic value")
        _active = _active | {id(value)}
    if value is None or t is bool or t is int or t is str:
        return {"t": t.__name__, "v": value} if t is not str else {"t": "str", "v": value}
    if t is float:
        return {"t": "float", "v": _float_token(value)}
    if t is complex:
        return {"t": "complex", "v": [_float_token(value.real), _float_token(value.imag)]}
    if t is bytes:
        return {"t": "bytes", "v": value.hex()}
    if t is bytearray:
        return {"t": "bytearray", "v": bytes(value).hex()}
    if t is list or t is tuple:
        return {"t": t.__name__, "v": [encode(v, _active) for v in value]}
    if t is set or t is frozenset:
        items = sorted((encode(v, _active) for v in value), key=lambda e: canon_repr_encoded(e))
        return {"t": t.__name__, "v": items}
    if t is dict:
        return {"t": "dict", "v": [[encode(k, _active), encode(v, _active)] for k, v in value.items()]}
    raise CodecError(f"cannot encode value of type {t.__module__}.{t.__qualname__}")


def decode(data: Any) -> Any:
    t, v = data["t"], data["v"]
    if t == "NoneType":
        return None
    if t in ("bool", "int", "str"):
        return v
    if t == "float":
        return float(v)
    if t == "complex":
        return complex(float(v[0]), float(v[1]))
    if t == "bytes":
        return bytes.fromhex(v)
    if t == "bytearray":
        return bytearray.fromhex(v)
    if t == "list":
        return [decode(x) for x in v]
    if t == "tuple":
        return tuple(decode(x) for x in v)
    if t == "set":
        return {decode(x) for x in v}
    if t == "frozenset":
        return frozenset(decode(x) for x in v)
    if t == "dict":
        return {decode(k): decode(x) for k, x in v}
    raise CodecError(f"unknown tag {t!r}")


def canon_repr_encoded(data: Any) -> str:
    t, v = data["t"], data["v"]
    if t == "NoneType":
        return "None"
    if t in ("bool", "int", "str"):
        return repr(v)
    if t == "float":
        return f"float({v!r})" if v in ("nan", "inf", "-inf") else v
    if t == "complex":
        return f"complex(float({v[0]!r}), float({v[1]!r}))"
    if t == "bytes":
        return repr(bytes.fromhex(v))
    if t == "bytearray":
        return f"bytearray({bytes.fromhex(v)!r})"
    if t == "list":
        return "[" + ", ".join(canon_repr_encoded(x) for x in v) + "]"
    if t == "tuple":
        inner = ", ".join(canon_repr_encoded(x) for x in v)
        return f"({inner},)" if len(v) == 1 else f"({inner})"
    if t in ("set", "frozenset"):
        inner = ", ".join(canon_repr_encoded(x) for x in v)
        if t == "set":
            return "{" + inner + "}" if v else "set()"
        return f"frozenset({{{inner}}})" if v else "frozenset()"
    if t == "dict":
        return "{" + ", ".join(f"{canon_repr_encoded(k)}: {canon_repr_encoded(x)}" for k, x in v) + "}"
    raise CodecError(f"unknown tag {t!r}")


def _fallback_repr(value: Any, active: frozenset[int]) -> str:
    t = type(value)
    if t in (list, tuple, set, frozenset, dict):
        if id(value) in active:
            return repr(value)
        active = active | {id(value)}
    if t is list:
        return "[" + ", ".join(_fallback_repr(v, active) for v in value) + "]"
    if t is tuple:
        inner = ", ".join(_fallback_repr(v, active) for v in value)
        return f"({inner},)" if len(value) == 1 else f"({inner})"
    if t is set:
        items = sorted(_fallback_repr(v, active) for v in value)
        return "{" + ", ".join(items) + "}" if items else "set()"
    if t is frozenset:
        items = sorted(_fallback_repr(v, active) for v in value)
        return f"frozenset({{{', '.join(items)}}})" if items else "frozenset()"
    if t is dict:
        return "{" + ", ".join(
            f"{_fallback_repr(k, active)}: {_fallback_repr(v, active)}" for k, v in value.items()
        ) + "}"
    return repr(value)


def canon_repr(value: Any) -> str:
    """Hash-seed independent repr. Falls back to canonical repr for values `encode` does not support."""
    try:
        return canon_repr_encoded(encode(value))
    except (CodecError, RecursionError):
        try:
            return _fallback_repr(value, frozenset())
        except Exception:
            return f"<unreprable {type(value).__name__}>"

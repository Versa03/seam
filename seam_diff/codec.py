"""Deterministic JSON-safe encoding and repr for generated inputs.

Inputs come from Hypothesis and are plain data: builtins plus the allowlisted rich types (Decimal,
Fraction, date/time/datetime/timedelta, range, slice, UUID, ipaddress, compiled regex and pure
paths). `encode` makes them storable in receipt.json so `seam repro` can replay them.
`canon_repr` is a repr that does not depend on PYTHONHASHSEED (set and frozenset elements are
sorted by their own canonical repr), so receipts are byte-identical across runs.
"""
from __future__ import annotations

import datetime as _dt
import ipaddress
import math
import re
import uuid as _uuid
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any


class CodecError(ValueError):
    pass


ALLOWED_TAGS: frozenset[str] = frozenset({
    "NoneType", "bool", "int", "str", "float", "complex", "bytes", "bytearray",
    "list", "tuple", "set", "frozenset", "dict",
    "decimal", "fraction", "date", "time", "datetime", "timedelta",
    "range", "slice", "uuid",
    "ipv4_address", "ipv6_address", "ipv4_network", "ipv6_network",
    "ipv4_interface", "ipv6_interface",
    "regex", "pure_posix_path", "pure_windows_path",
})

_IP_TAGS = {
    ipaddress.IPv4Address: "ipv4_address",
    ipaddress.IPv6Address: "ipv6_address",
    ipaddress.IPv4Network: "ipv4_network",
    ipaddress.IPv6Network: "ipv6_network",
    ipaddress.IPv4Interface: "ipv4_interface",
    ipaddress.IPv6Interface: "ipv6_interface",
}
_IP_DECODERS = {
    "ipv4_address": ipaddress.IPv4Address,
    "ipv6_address": ipaddress.IPv6Address,
    "ipv4_network": ipaddress.IPv4Network,
    "ipv6_network": ipaddress.IPv6Network,
    "ipv4_interface": ipaddress.IPv4Interface,
    "ipv6_interface": ipaddress.IPv6Interface,
}
_IP_NAMES = {
    "ipv4_address": "IPv4Address",
    "ipv6_address": "IPv6Address",
    "ipv4_network": "IPv4Network",
    "ipv6_network": "IPv6Network",
    "ipv4_interface": "IPv4Interface",
    "ipv6_interface": "IPv6Interface",
}

_TAG_KEYS: dict[str, frozenset[str]] = {
    "NoneType": frozenset({"t", "v"}),
    "bool": frozenset({"t", "v"}),
    "int": frozenset({"t", "v"}),
    "str": frozenset({"t", "v"}),
    "float": frozenset({"t", "v"}),
    "complex": frozenset({"t", "v"}),
    "bytes": frozenset({"t", "v"}),
    "bytearray": frozenset({"t", "v"}),
    "list": frozenset({"t", "v"}),
    "tuple": frozenset({"t", "v"}),
    "set": frozenset({"t", "v"}),
    "frozenset": frozenset({"t", "v"}),
    "dict": frozenset({"t", "v"}),
    "decimal": frozenset({"t", "v"}),
    "fraction": frozenset({"t", "n", "d"}),
    "date": frozenset({"t", "v"}),
    "time": frozenset({"t", "v", "tz", "fold"}),
    "datetime": frozenset({"t", "v", "tz", "fold"}),
    "timedelta": frozenset({"t", "d", "s", "us"}),
    "range": frozenset({"t", "start", "stop", "step"}),
    "slice": frozenset({"t", "start", "stop", "step"}),
    "uuid": frozenset({"t", "v"}),
    "ipv4_address": frozenset({"t", "v"}),
    "ipv6_address": frozenset({"t", "v"}),
    "ipv4_network": frozenset({"t", "v"}),
    "ipv6_network": frozenset({"t", "v"}),
    "ipv4_interface": frozenset({"t", "v"}),
    "ipv6_interface": frozenset({"t", "v"}),
    "regex": frozenset({"t", "p", "pt", "f"}),
    "pure_posix_path": frozenset({"t", "v"}),
    "pure_windows_path": frozenset({"t", "v"}),
}

_MAX_DEPTH = 32
_MAX_NODES = 100_000
_MAX_STRING = 100_000
_MAX_INT_BITS = 14_000

_HEX_RE = re.compile(r"(?:[0-9a-f]{2})*")
_DECIMAL_RE = re.compile(
    r"[+-]?(?:(?:\d+(?:\.\d*)?)|(?:\.\d+))(?:[eE][+-]?\d+)?"
    r"|[+-]?(?:[sS]?[nN][aA][nN]|[iI][nN][fF](?:[iI][nN][iI][tT][yY])?)"
)


def _float_token(x: float) -> str:
    if math.isnan(x):
        return "nan"
    if math.isinf(x):
        return "inf" if x > 0 else "-inf"
    return repr(x)


def _tz_encode(tz: Any) -> Any:
    if tz is None:
        return None
    if tz is _dt.timezone.utc:
        return {"utc": True}
    if type(tz) is not _dt.timezone:
        raise CodecError(
            f"cannot encode tzinfo of type {type(tz).__module__}.{type(tz).__qualname__}"
        )
    offset = tz.utcoffset(None)
    if offset is None:  # pragma: no cover - a fixed timezone always has an offset
        raise CodecError("cannot encode tzinfo without a fixed offset")
    name = tz.tzname(None)
    if name == _dt.timezone(offset).tzname(None):
        name = None
    return {"d": offset.days, "s": offset.seconds, "us": offset.microseconds, "name": name}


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
    if t is Decimal:
        return {"t": "decimal", "v": str(value)}
    if t is Fraction:
        return {"t": "fraction", "n": value.numerator, "d": value.denominator}
    if t is _dt.datetime:
        return {
            "t": "datetime",
            "v": value.replace(tzinfo=None).isoformat(),
            "tz": _tz_encode(value.tzinfo),
            "fold": value.fold,
        }
    if t is _dt.date:
        return {"t": "date", "v": value.isoformat()}
    if t is _dt.time:
        return {
            "t": "time",
            "v": value.replace(tzinfo=None).isoformat(),
            "tz": _tz_encode(value.tzinfo),
            "fold": value.fold,
        }
    if t is _dt.timedelta:
        return {"t": "timedelta", "d": value.days, "s": value.seconds, "us": value.microseconds}
    if t is range:
        if value.step == 0:  # pragma: no cover - range() itself rejects a zero step
            raise CodecError("range step must not be zero")
        return {"t": "range", "start": value.start, "stop": value.stop, "step": value.step}
    if t is slice:
        return {
            "t": "slice",
            "start": encode(value.start, _active),
            "stop": encode(value.stop, _active),
            "step": encode(value.step, _active),
        }
    if t is _uuid.UUID:
        return {"t": "uuid", "v": str(value)}
    ip_tag = _IP_TAGS.get(t)
    if ip_tag is not None:
        return {"t": ip_tag, "v": str(value)}
    if t is re.Pattern:
        pattern = value.pattern
        if type(pattern) is str:
            return {"t": "regex", "p": pattern, "pt": "str", "f": int(value.flags)}
        if type(pattern) is bytes:
            return {"t": "regex", "p": pattern.hex(), "pt": "bytes", "f": int(value.flags)}
        raise CodecError("cannot encode regex pattern")  # pragma: no cover - patterns are str or bytes
    if t is PurePosixPath:
        return {"t": "pure_posix_path", "v": str(value)}
    if t is PureWindowsPath:
        return {"t": "pure_windows_path", "v": str(value)}
    raise CodecError(f"cannot encode value of type {t.__module__}.{t.__qualname__}")


def decode(data: Any) -> Any:
    if data is None:
        raise CodecError("cannot decode a null value")
    validate_encoded(data)
    try:
        return _decode_node(data)
    except CodecError:
        raise
    except Exception as exc:
        raise CodecError(f"cannot decode encoded value: {exc}") from exc


def _decode_node(node: dict) -> Any:
    t = node["t"]
    if t == "NoneType":
        return None
    if t in ("bool", "int", "str"):
        return node["v"]
    if t == "float":
        return float(node["v"])
    if t == "complex":
        v = node["v"]
        return complex(float(v[0]), float(v[1]))
    if t == "bytes":
        return bytes.fromhex(node["v"])
    if t == "bytearray":
        return bytearray.fromhex(node["v"])
    if t == "list":
        return [_decode_node(x) for x in node["v"]]
    if t == "tuple":
        return tuple(_decode_node(x) for x in node["v"])
    if t == "set":
        return {_decode_node(x) for x in node["v"]}
    if t == "frozenset":
        return frozenset(_decode_node(x) for x in node["v"])
    if t == "dict":
        return {_decode_node(k): _decode_node(x) for k, x in node["v"]}
    if t == "decimal":
        return Decimal(node["v"])
    if t == "fraction":
        return Fraction(node["n"], node["d"])
    if t == "date":
        return _dt.date.fromisoformat(node["v"])
    if t == "time":
        return _dt.time.fromisoformat(node["v"]).replace(
            tzinfo=_decode_tz(node["tz"]), fold=node["fold"]
        )
    if t == "datetime":
        return _dt.datetime.fromisoformat(node["v"]).replace(
            tzinfo=_decode_tz(node["tz"]), fold=node["fold"]
        )
    if t == "timedelta":
        return _dt.timedelta(days=node["d"], seconds=node["s"], microseconds=node["us"])
    if t == "range":
        return range(node["start"], node["stop"], node["step"])
    if t == "slice":
        return slice(
            _decode_node(node["start"]), _decode_node(node["stop"]), _decode_node(node["step"])
        )
    if t == "uuid":
        return _uuid.UUID(node["v"])
    decoder = _IP_DECODERS.get(t)
    if decoder is not None:
        return decoder(node["v"])
    if t == "regex":
        pattern = node["p"] if node["pt"] == "str" else bytes.fromhex(node["p"])
        return re.compile(pattern, node["f"])
    if t == "pure_posix_path":
        return PurePosixPath(node["v"])
    if t == "pure_windows_path":
        return PureWindowsPath(node["v"])
    raise CodecError(f"unknown tag {t!r}")  # pragma: no cover - validate_encoded rejects these


def _decode_tz(tz: Any) -> Any:
    if tz is None:
        return None
    if "utc" in tz:
        return _dt.timezone.utc
    offset = _dt.timedelta(days=tz["d"], seconds=tz["s"], microseconds=tz["us"])
    if tz["name"] is None:
        return _dt.timezone(offset)
    return _dt.timezone(offset, tz["name"])


def _timedelta_repr(days: int, seconds: int, microseconds: int) -> str:
    parts = []
    if days:
        parts.append(f"days={days}")
    if seconds:
        parts.append(f"seconds={seconds}")
    if microseconds:
        parts.append(f"microseconds={microseconds}")
    return "datetime.timedelta(" + (", ".join(parts) if parts else "0") + ")"


def _tz_repr(tz: Any) -> str:
    if "utc" in tz:
        return "datetime.timezone.utc"
    offset = _timedelta_repr(tz["d"], tz["s"], tz["us"])
    if tz["name"] is not None:
        return f"datetime.timezone({offset}, {tz['name']!r})"
    return f"datetime.timezone({offset})"


def _time_canon(parsed: _dt.time) -> list[str]:
    parts = [str(parsed.hour), str(parsed.minute)]
    if parsed.second or parsed.microsecond:
        parts.append(str(parsed.second))
    if parsed.microsecond:
        parts.append(str(parsed.microsecond))
    return parts


def _parse_naive_time(text: Any) -> _dt.time:
    if type(text) is not str:
        raise CodecError("time value must be a string")
    try:
        parsed = _dt.time.fromisoformat(text)
    except ValueError as exc:
        raise CodecError(f"invalid time value {text!r}") from exc
    if parsed.tzinfo is not None or parsed.isoformat() != text:
        raise CodecError(f"invalid time value {text!r}")
    return parsed


def _parse_naive_datetime(text: Any) -> _dt.datetime:
    if type(text) is not str:
        raise CodecError("datetime value must be a string")
    try:
        parsed = _dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise CodecError(f"invalid datetime value {text!r}") from exc
    if parsed.tzinfo is not None or parsed.isoformat() != text:
        raise CodecError(f"invalid datetime value {text!r}")
    return parsed


def canon_repr_encoded(data: Any) -> str:
    if type(data) is not dict:
        raise CodecError("encoded value must be a tagged object")
    t = data.get("t")
    if t == "NoneType":
        return "None"
    if t in ("bool", "int", "str"):
        return repr(data["v"])
    if t == "float":
        v = data["v"]
        return f"float({v!r})" if v in ("nan", "inf", "-inf") else v
    if t == "complex":
        v = data["v"]
        return f"complex(float({v[0]!r}), float({v[1]!r}))"
    if t == "bytes":
        return repr(bytes.fromhex(data["v"]))
    if t == "bytearray":
        return f"bytearray({bytes.fromhex(data['v'])!r})"
    if t == "list":
        return "[" + ", ".join(canon_repr_encoded(x) for x in data["v"]) + "]"
    if t == "tuple":
        v = data["v"]
        inner = ", ".join(canon_repr_encoded(x) for x in v)
        return f"({inner},)" if len(v) == 1 else f"({inner})"
    if t in ("set", "frozenset"):
        v = data["v"]
        inner = ", ".join(canon_repr_encoded(x) for x in v)
        if t == "set":
            return "{" + inner + "}" if v else "set()"
        return f"frozenset({{{inner}}})" if v else "frozenset()"
    if t == "dict":
        return "{" + ", ".join(
            f"{canon_repr_encoded(k)}: {canon_repr_encoded(x)}" for k, x in data["v"]
        ) + "}"
    if t == "decimal":
        return f"Decimal({data['v']!r})"
    if t == "fraction":
        return f"Fraction({data['n']}, {data['d']})"
    if t == "date":
        parsed = _dt.date.fromisoformat(data["v"])
        return f"datetime.date({parsed.year}, {parsed.month}, {parsed.day})"
    if t == "time":
        parts = _time_canon(_parse_naive_time(data["v"]))
        if data["tz"] is not None:
            parts.append(f"tzinfo={_tz_repr(data['tz'])}")
        if data["fold"] == 1:
            parts.append("fold=1")
        return "datetime.time(" + ", ".join(parts) + ")"
    if t == "datetime":
        parsed = _parse_naive_datetime(data["v"])
        parts = [
            str(parsed.year), str(parsed.month), str(parsed.day),
            str(parsed.hour), str(parsed.minute),
        ]
        if parsed.second or parsed.microsecond:
            parts.append(str(parsed.second))
        if parsed.microsecond:
            parts.append(str(parsed.microsecond))
        if data["tz"] is not None:
            parts.append(f"tzinfo={_tz_repr(data['tz'])}")
        if data["fold"] == 1:
            parts.append("fold=1")
        return "datetime.datetime(" + ", ".join(parts) + ")"
    if t == "timedelta":
        return _timedelta_repr(data["d"], data["s"], data["us"])
    if t == "range":
        if data["step"] == 1:
            return f"range({data['start']}, {data['stop']})"
        return f"range({data['start']}, {data['stop']}, {data['step']})"
    if t == "slice":
        return (
            f"slice({canon_repr_encoded(data['start'])}, "
            f"{canon_repr_encoded(data['stop'])}, {canon_repr_encoded(data['step'])})"
        )
    if t == "uuid":
        return f"UUID({data['v']!r})"
    ip_name = _IP_NAMES.get(t)
    if ip_name is not None:
        return f"{ip_name}({data['v']!r})"
    if t == "regex":
        p, pt, f = data["p"], data["pt"], data["f"]
        pattern_repr = repr(p) if pt == "str" else repr(bytes.fromhex(p))
        if f:
            return f"re.compile({pattern_repr}, {f})"
        return f"re.compile({pattern_repr})"
    if t == "pure_posix_path":
        return f"PurePosixPath({data['v']!r})"
    if t == "pure_windows_path":
        return f"PureWindowsPath({data['v']!r})"
    raise CodecError(f"unknown tag {t!r}")


def validate_encoded(
    value: Any,
    *,
    max_depth: int = _MAX_DEPTH,
    max_nodes: int = _MAX_NODES,
    max_string: int = _MAX_STRING,
) -> None:
    """Check that `value` is a well-formed tagged encoding, without building any Python objects
    from it. `None` (an absent encoding) is accepted. Raises CodecError on any violation."""
    if value is None:
        return
    for name, bound in (("max_depth", max_depth), ("max_nodes", max_nodes), ("max_string", max_string)):
        if type(bound) is not int or bound < 0:
            raise CodecError(f"{name} must be a non-negative integer")

    budget = [max_nodes]

    def fail(message: str) -> None:
        raise CodecError(message)

    def check_int(x: Any, where: str) -> None:
        if type(x) is not int:
            fail(f"{where} must be an integer")
        if x.bit_length() > _MAX_INT_BITS:
            fail(f"{where} is too large")

    def check_str(x: Any, where: str, limit: int = max_string) -> None:
        if type(x) is not str:
            fail(f"{where} must be a string")
        if len(x) > limit:
            fail(f"{where} is too long")

    def check_hex(x: Any, where: str) -> None:
        if type(x) is not str:
            fail(f"{where} must be a hex string")
        if len(x) > 2 * max_string:
            fail(f"{where} is too long")
        if len(x) % 2 or _HEX_RE.fullmatch(x) is None:
            fail(f"{where} is not lowercase hex")

    def check_float_token(x: Any, where: str) -> None:
        if type(x) is not str:
            fail(f"{where} must be a string token")
        if x in ("nan", "inf", "-inf"):
            return
        if len(x) > 64:
            fail(f"{where} is not a valid float token")
        try:
            parsed = float(x)
        except ValueError:
            fail(f"{where} is not a valid float token")
        if not math.isfinite(parsed) or repr(parsed) != x:
            fail(f"{where} is not a valid float token")

    def check_tz(tz: Any) -> None:
        if tz is None:
            return
        if type(tz) is not dict:
            fail("tz must be null or an object")
        keys = set(tz.keys())
        if keys == {"utc"}:
            if tz["utc"] is not True:
                fail("tz.utc must be true")
            return
        if keys != {"d", "s", "us", "name"}:
            fail("tz must be null, {utc: true}, or a fixed offset object")
        d, s, us, name = tz["d"], tz["s"], tz["us"], tz["name"]
        check_int(d, "tz.d")
        check_int(s, "tz.s")
        check_int(us, "tz.us")
        if name is not None:
            check_str(name, "tz.name")
        try:
            offset = _dt.timedelta(days=d, seconds=s, microseconds=us)
            if name is None:
                _dt.timezone(offset)
            else:
                _dt.timezone(offset, name)
        except (ValueError, OverflowError, TypeError) as exc:
            fail(f"invalid tz: {exc}")
        if (offset.days, offset.seconds, offset.microseconds) != (d, s, us):
            fail("tz offset components are not normalized")

    def walk(node: Any, depth: int) -> bool:
        """Validate one node and return whether its decoded value is hashable."""
        if depth > max_depth:
            fail(f"encoded value is nested deeper than {max_depth} levels")
        budget[0] -= 1
        if budget[0] < 0:
            fail("encoded value has too many nodes")
        if type(node) is not dict:
            fail("encoded value must be a tagged object")
        tag = node.get("t")
        if type(tag) is not str or tag not in ALLOWED_TAGS:
            fail(f"unknown tag {tag!r}")
        if set(node.keys()) != _TAG_KEYS[tag]:
            fail(f"tag {tag!r} must have exactly keys {sorted(_TAG_KEYS[tag])}")
        if tag == "NoneType":
            if node["v"] is not None:
                fail("NoneType value must be null")
        elif tag == "bool":
            if type(node["v"]) is not bool:
                fail("bool value must be true or false")
        elif tag == "int":
            check_int(node["v"], "int value")
        elif tag == "str":
            check_str(node["v"], "str value")
        elif tag == "float":
            check_float_token(node["v"], "float value")
        elif tag == "complex":
            v = node["v"]
            if type(v) is not list or len(v) != 2:
                fail("complex value must be a pair of float tokens")
            check_float_token(v[0], "complex real part")
            check_float_token(v[1], "complex imaginary part")
        elif tag in ("bytes", "bytearray"):
            check_hex(node["v"], f"{tag} value")
        elif tag in ("list", "tuple", "set", "frozenset"):
            v = node["v"]
            if type(v) is not list:
                fail(f"{tag} value must be a list")
            if len(v) > max_nodes:
                fail(f"{tag} value has too many items")
            all_hashable = True
            for item in v:
                if not walk(item, depth + 1):
                    all_hashable = False
            if tag in ("set", "frozenset") and not all_hashable:
                fail(f"{tag} elements must be hashable")
            return tag in ("tuple", "frozenset") and all_hashable
        elif tag == "dict":
            v = node["v"]
            if type(v) is not list:
                fail("dict value must be a list of pairs")
            if len(v) > max_nodes:
                fail("dict value has too many items")
            for pair in v:
                if type(pair) is not list or len(pair) != 2:
                    fail("dict entry must be a [key, value] pair")
                if not walk(pair[0], depth + 1):
                    fail("dict keys must be hashable")
                walk(pair[1], depth + 1)
        elif tag == "decimal":
            v = node["v"]
            check_str(v, "decimal value")
            if _DECIMAL_RE.fullmatch(v) is None:
                fail(f"invalid decimal value {v!r}")
            try:
                parsed_decimal = Decimal(v)
            except InvalidOperation:
                fail(f"invalid decimal value {v!r}")
            if str(parsed_decimal) != v:
                fail(f"non-canonical decimal value {v!r}")
        elif tag == "fraction":
            n, d = node["n"], node["d"]
            check_int(n, "fraction numerator")
            check_int(d, "fraction denominator")
            if d <= 0:
                fail("fraction denominator must be positive")
            if math.gcd(n, d) != 1:
                fail("fraction must be in lowest terms")
        elif tag == "date":
            v = node["v"]
            check_str(v, "date value", 64)
            try:
                parsed_date = _dt.date.fromisoformat(v)
            except ValueError:
                fail(f"invalid date value {v!r}")
            if parsed_date.isoformat() != v:
                fail(f"invalid date value {v!r}")
        elif tag in ("time", "datetime"):
            v = node["v"]
            check_str(v, f"{tag} value", 64)
            try:
                if tag == "time":
                    parsed_temporal = _dt.time.fromisoformat(v)
                else:
                    parsed_temporal = _dt.datetime.fromisoformat(v)
            except ValueError:
                fail(f"invalid {tag} value {v!r}")
            if parsed_temporal.tzinfo is not None or parsed_temporal.isoformat() != v:
                fail(f"invalid {tag} value {v!r}")
            check_tz(node["tz"])
            fold = node["fold"]
            if type(fold) is not int or fold not in (0, 1):
                fail(f"{tag} fold must be 0 or 1")
        elif tag == "timedelta":
            d, s, us = node["d"], node["s"], node["us"]
            check_int(d, "timedelta days")
            check_int(s, "timedelta seconds")
            check_int(us, "timedelta microseconds")
            try:
                td = _dt.timedelta(days=d, seconds=s, microseconds=us)
            except OverflowError:
                fail("timedelta value is out of range")
            if (td.days, td.seconds, td.microseconds) != (d, s, us):
                fail("timedelta components are not normalized")
        elif tag == "range":
            check_int(node["start"], "range start")
            check_int(node["stop"], "range stop")
            check_int(node["step"], "range step")
            if node["step"] == 0:
                fail("range step must not be zero")
        elif tag == "slice":
            for key in ("start", "stop", "step"):
                walk(node[key], depth + 1)
            return False
        elif tag == "uuid":
            v = node["v"]
            check_str(v, "uuid value", 64)
            try:
                parsed_uuid = _uuid.UUID(v)
            except ValueError:
                fail(f"invalid uuid value {v!r}")
            if str(parsed_uuid) != v:
                fail(f"invalid uuid value {v!r}")
        elif tag in _IP_DECODERS:
            v = node["v"]
            check_str(v, f"{tag} value", 64)
            try:
                parsed_ip = _IP_DECODERS[tag](v)
            except ValueError:
                fail(f"invalid {tag} value {v!r}")
            if str(parsed_ip) != v:
                fail(f"invalid {tag} value {v!r}")
        elif tag == "regex":
            p, pt, f = node["p"], node["pt"], node["f"]
            if pt not in ("str", "bytes"):
                fail("regex pattern type must be 'str' or 'bytes'")
            if pt == "str":
                check_str(p, "regex pattern")
            else:
                check_hex(p, "regex pattern")
            check_int(f, "regex flags")
            if f < 0 or f.bit_length() > 32:
                fail("regex flags are out of range")
            pattern = p if pt == "str" else bytes.fromhex(p)
            try:
                re.compile(pattern, f)
            except (re.error, ValueError, TypeError, OverflowError) as exc:
                fail(f"invalid regex: {exc}")
        elif tag in ("pure_posix_path", "pure_windows_path"):
            v = node["v"]
            check_str(v, f"{tag} value")
            path_cls = PurePosixPath if tag == "pure_posix_path" else PureWindowsPath
            if str(path_cls(v)) != v:
                fail(f"invalid {tag} value {v!r}")
        return True

    walk(value, 0)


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

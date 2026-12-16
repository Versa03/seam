import datetime
import ipaddress
import json
import math
import os
import re
import subprocess
import sys
import uuid
from datetime import date, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from seam_diff.codec import ALLOWED_TAGS, CodecError, canon_repr, decode, encode, validate_encoded

ROOT = Path(__file__).resolve().parent.parent


def test_round_trip_builtins():
    value = ([1, 2.5, "x", b"\x00"], {"k": (True, None)}, {3, 1, 2}, frozenset({"a"}), 1 + 2j)
    assert decode(encode(value)) == value


def test_special_floats_round_trip():
    nan, negzero = decode(encode((float("nan"), -0.0)))
    assert math.isnan(nan)
    assert math.copysign(1, negzero) == -1


def test_canon_repr_sorts_sets():
    assert canon_repr({"b", "a", "c"}) == "{'a', 'b', 'c'}"
    assert canon_repr((float("nan"),)) == "(float('nan'),)"


def test_canon_repr_fallback_sorts_sets_of_dates():
    value = {date(2020, 1, 1), date(2020, 1, 2), date(2020, 1, 3)}
    assert canon_repr(value) == (
        "{datetime.date(2020, 1, 1), datetime.date(2020, 1, 2), datetime.date(2020, 1, 3)}"
    )
    assert canon_repr([value]) == "[" + canon_repr(value) + "]"
    assert canon_repr(frozenset(value)) == "frozenset(" + canon_repr(value) + ")"


def test_canon_repr_fallback_dates_stable_across_hash_seeds():
    code = (
        "from datetime import date; from seam_diff.codec import canon_repr; "
        "print(canon_repr({date(2020,1,1), date(2020,1,2), date(2020,1,3)}))"
    )
    outputs = []
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONHASHSEED": seed}
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr
        outputs.append(proc.stdout)
    assert outputs[0] == outputs[1]


# ---------------------------------------------------------------- rich types

RICH_VALUES = [
    Decimal("0.10"),
    Decimal("-0"),
    Fraction(-3, 7),
    date(2020, 1, 2),
    datetime.time(13, 58, 35, 131073, fold=1),
    datetime.time(12, 0, tzinfo=timezone.utc),
    datetime.datetime(2020, 1, 2, 3, 4, tzinfo=timezone(timedelta(hours=5))),
    datetime.datetime(2020, 1, 2, 3, 4, 5, 6, tzinfo=timezone(timedelta(hours=-3), "X"), fold=1),
    datetime.datetime(2020, 1, 2, 3, 4, tzinfo=timezone.utc),
    timedelta(days=-1, microseconds=5),
    timedelta(0),
    range(5),
    range(1, 10, 3),
    slice(None, 5, None),
    slice(Decimal("1.5"), 2, -1),
    uuid.UUID("12345678-1234-5678-1234-567812345678"),
    ipaddress.IPv4Address("1.2.3.4"),
    ipaddress.IPv6Address("::1"),
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv6Network("2001:db8::/32"),
    ipaddress.IPv4Interface("10.0.0.1/8"),
    ipaddress.IPv6Interface("::1/128"),
    re.compile("a+"),
    re.compile(b"a+", re.I),
    PurePosixPath("/a/b"),
    PureWindowsPath("a/b"),
]


@pytest.mark.parametrize("value", RICH_VALUES, ids=lambda v: type(v).__name__)
def test_rich_types_round_trip(value):
    encoded = encode(value)
    validate_encoded(encoded)
    json.dumps(encoded)
    assert decode(encoded) == value
    assert encode(decode(encoded)) == encoded


def test_rich_set_elements_sort_deterministically():
    value = {Decimal("0.5"), Decimal("0.10"), Fraction(1, 3)}
    assert canon_repr(value) == "{Decimal('0.10'), Decimal('0.5'), Fraction(1, 3)}"
    assert decode(encode(value)) == value


def test_decimal_special_values_keep_their_spelling():
    for text in ("NaN", "-NaN", "sNaN", "-sNaN", "Infinity", "-Infinity", "-0", "0.00", "1E+2"):
        encoded = encode(Decimal(text))
        assert encoded == {"t": "decimal", "v": text}
        assert str(decode(encoded)) == text


def test_temporal_round_trip_keeps_fold_and_tzinfo():
    values = [
        datetime.time(1, 2, 3, 4, tzinfo=timezone(timedelta(hours=2)), fold=1),
        datetime.datetime(2020, 5, 6, 7, 8, 9, 10, tzinfo=timezone(timedelta(hours=-2), "N"), fold=1),
        datetime.datetime(2020, 5, 6, tzinfo=timezone.utc),
        datetime.datetime(2020, 5, 6),
    ]
    for value in values:
        decoded = decode(encode(value))
        assert decoded == value
        assert decoded.fold == value.fold
        assert decoded.tzname() == value.tzname()
        if value.tzinfo is not None:
            assert type(decoded.tzinfo) is timezone


def test_encode_rejects_unsupported_and_non_exact_types():
    class Tz(datetime.tzinfo):
        def utcoffset(self, dt):
            return timedelta(0)

        def dst(self, dt):
            return timedelta(0)

        def tzname(self, dt):
            return "custom"

    class Custom:
        pass

    for value in (Custom(), Path("a/b"), datetime.datetime(2020, 1, 1, tzinfo=Tz())):
        with pytest.raises(CodecError):
            encode(value)


@pytest.mark.parametrize(
    "value,expected",
    [
        (Decimal("0.10"), "Decimal('0.10')"),
        (Fraction(-3, 7), "Fraction(-3, 7)"),
        (date(2020, 1, 2), "datetime.date(2020, 1, 2)"),
        (datetime.time(13, 58, 35, 131073, fold=1), "datetime.time(13, 58, 35, 131073, fold=1)"),
        (datetime.time(12, 0, tzinfo=timezone.utc), "datetime.time(12, 0, tzinfo=datetime.timezone.utc)"),
        (
            datetime.datetime(2020, 1, 2, 3, 4, tzinfo=timezone(timedelta(hours=5))),
            "datetime.datetime(2020, 1, 2, 3, 4, "
            "tzinfo=datetime.timezone(datetime.timedelta(seconds=18000)))",
        ),
        (
            datetime.datetime(2020, 1, 2, 3, 4, 5, 6, tzinfo=timezone(timedelta(hours=-3), "X"), fold=1),
            "datetime.datetime(2020, 1, 2, 3, 4, 5, 6, "
            "tzinfo=datetime.timezone(datetime.timedelta(days=-1, seconds=75600), 'X'), fold=1)",
        ),
        (timedelta(days=-1, microseconds=5), "datetime.timedelta(days=-1, microseconds=5)"),
        (timedelta(0), "datetime.timedelta(0)"),
        (range(5), "range(0, 5)"),
        (range(1, 10, 3), "range(1, 10, 3)"),
        (slice(None, 5, None), "slice(None, 5, None)"),
        (uuid.UUID("12345678-1234-5678-1234-567812345678"), "UUID('12345678-1234-5678-1234-567812345678')"),
        (ipaddress.IPv4Address("1.2.3.4"), "IPv4Address('1.2.3.4')"),
        (ipaddress.IPv6Address("::1"), "IPv6Address('::1')"),
        (ipaddress.IPv4Network("10.0.0.0/8"), "IPv4Network('10.0.0.0/8')"),
        (ipaddress.IPv6Network("2001:db8::/32"), "IPv6Network('2001:db8::/32')"),
        (ipaddress.IPv4Interface("10.0.0.1/8"), "IPv4Interface('10.0.0.1/8')"),
        (ipaddress.IPv6Interface("::1/128"), "IPv6Interface('::1/128')"),
        (PurePosixPath("/a/b"), "PurePosixPath('/a/b')"),
    ],
)
def test_canon_repr_rich_values(value, expected):
    assert canon_repr(value) == expected


def test_canon_repr_rich_values_for_patterns_and_windows_paths():
    text_pattern = re.compile("a+")
    assert canon_repr(text_pattern) == f"re.compile('a+', {int(text_pattern.flags)})"
    bytes_pattern = re.compile(b"a+", re.I)
    assert canon_repr(bytes_pattern) == f"re.compile(b'a+', {int(bytes_pattern.flags)})"
    windows = PureWindowsPath("a/b")
    assert canon_repr(windows) == f"PureWindowsPath({str(windows)!r})"


def test_canon_repr_rich_sets_stable_across_hash_seeds():
    code = (
        "from datetime import date, datetime; from decimal import Decimal; "
        "from fractions import Fraction; from seam_diff.codec import canon_repr; "
        "print(canon_repr({Decimal('0.5'), Decimal('0.10'), Fraction(1, 2), "
        "date(2020, 1, 2), date(2020, 1, 1), datetime(2020, 1, 1, 1, 2)}))"
    )
    outputs = []
    for seed in ("1", "2", "3"):
        env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONHASHSEED": seed}
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr
        outputs.append(proc.stdout)
    assert len(set(outputs)) == 1


# ---------------------------------------------------------------- validation


def test_allowed_tags_lists_the_contract_tags():
    assert ALLOWED_TAGS == frozenset({
        "NoneType", "bool", "int", "str", "float", "complex", "bytes", "bytearray",
        "list", "tuple", "set", "frozenset", "dict",
        "decimal", "fraction", "date", "time", "datetime", "timedelta",
        "range", "slice", "uuid",
        "ipv4_address", "ipv6_address", "ipv4_network", "ipv6_network",
        "ipv4_interface", "ipv6_interface",
        "regex", "pure_posix_path", "pure_windows_path",
    })
    assert len(ALLOWED_TAGS) == 31


def test_validate_encoded_accepts_none_and_valid_encodings():
    assert validate_encoded(None) is None
    for value in RICH_VALUES:
        assert validate_encoded(encode(value)) is None


BAD_ENCODINGS = [
    {"t": "bogus", "v": None},
    {"t": "int", "v": True},
    {"t": "int", "v": 1, "extra": 0},
    {"t": "int"},
    {"t": "str", "v": 3},
    {"t": "float", "v": "1.50"},
    {"t": "float", "v": "nan", "x": 0},
    {"t": "bytes", "v": "0G"},
    {"t": "bytes", "v": "abc"},
    {"t": "decimal", "v": "0.1e2"},
    {"t": "decimal", "v": "not a number"},
    {"t": "fraction", "n": 2, "d": 4},
    {"t": "fraction", "n": 1, "d": 0},
    {"t": "fraction", "n": 1, "d": -2},
    {"t": "fraction", "n": True, "d": 1},
    {"t": "date", "v": "20200102"},
    {"t": "date", "v": "2020-13-01"},
    {"t": "time", "v": "12:00:00+05:00", "tz": None, "fold": 0},
    {"t": "time", "v": "12:00", "tz": None, "fold": 2},
    {"t": "time", "v": "12:00:00", "tz": {"utc": False}, "fold": 0},
    {"t": "time", "v": "12:00:00", "tz": {"d": 0, "s": 90000, "us": 0, "name": None}, "fold": 0},
    {"t": "datetime", "v": "2020-01-01 00:00:00", "tz": None, "fold": 0},
    {"t": "datetime", "v": "2020-01-01T00:00:00", "tz": {"utc": True}, "fold": 2},
    {"t": "timedelta", "d": 0, "s": 90000, "us": 0},
    {"t": "range", "start": 0, "stop": 5, "step": 0},
    {"t": "range", "start": True, "stop": 5, "step": 1},
    {"t": "slice", "start": {"t": "int", "v": 0}, "stop": {"t": "int", "v": 1}, "step": None},
    {"t": "set", "v": [{"t": "list", "v": []}]},
    {"t": "dict", "v": [[{"t": "tuple", "v": [{"t": "list", "v": []}]}, {"t": "int", "v": 1}]]},
    {"t": "dict", "v": [{"t": "int", "v": 1}]},
    {"t": "uuid", "v": "not-a-uuid"},
    {"t": "uuid", "v": "12345678123456781234567812345678"},
    {"t": "ipv4_address", "v": "01.2.3.4"},
    {"t": "ipv4_network", "v": "10.0.0.1/8"},
    {"t": "ipv6_interface", "v": "1.2.3.4/8"},
    {"t": "regex", "p": "a+", "pt": "text", "f": 0},
    {"t": "regex", "p": "(", "pt": "str", "f": 0},
    {"t": "regex", "p": "zz", "pt": "bytes", "f": 0},
    {"t": "regex", "p": "a", "pt": "str", "f": -1},
    {"t": "pure_windows_path", "v": "a/b"},
    {"t": "pure_posix_path", "v": 5},
]


@pytest.mark.parametrize("data", BAD_ENCODINGS, ids=range(len(BAD_ENCODINGS)))
def test_validate_encoded_rejects_malformed_nodes(data):
    with pytest.raises(CodecError):
        validate_encoded(data)


@pytest.mark.parametrize("data", [5, [], {}, {"t": "bogus", "v": None}])
def test_validate_encoded_rejects_non_tagged_values(data):
    with pytest.raises(CodecError):
        validate_encoded(data)


def test_validate_encoded_enforces_budgets():
    nested = {"t": "int", "v": 1}
    for _ in range(5):
        nested = {"t": "list", "v": [nested]}
    validate_encoded(nested, max_depth=5)
    with pytest.raises(CodecError):
        validate_encoded(nested, max_depth=4)
    with pytest.raises(CodecError):
        validate_encoded({"t": "list", "v": [{"t": "int", "v": i} for i in range(5)]}, max_nodes=5)
    with pytest.raises(CodecError):
        validate_encoded({"t": "str", "v": "abcdef"}, max_string=5)
    with pytest.raises(CodecError):
        validate_encoded({"t": "bytes", "v": "00" * 6}, max_string=5)


def test_decode_rejects_malformed_with_codec_error():
    for data in (None, {"t": "bogus", "v": None}, {"t": "range", "start": 0, "stop": 1, "step": 0}):
        with pytest.raises(CodecError):
            decode(data)

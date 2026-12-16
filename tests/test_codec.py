import math
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

from seam_diff.codec import canon_repr, decode, encode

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

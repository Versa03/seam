"""Observation comparator. See docs/CONTRACTS.md section 3."""
from __future__ import annotations

import math
from typing import Any

from seam_diff.model import DivergenceField, Observation

_SEQ_TAGS = frozenset({"list", "tuple", "set", "frozenset"})


def _float_eq(a: float, b: float, float_tol: float | None) -> bool:
    a_nan = math.isnan(a)
    b_nan = math.isnan(b)
    if a_nan or b_nan:
        return a_nan and b_nan
    if float_tol is not None:
        return math.isclose(a, b, rel_tol=float_tol, abs_tol=float_tol)
    return a == b and math.copysign(1, a) == math.copysign(1, b)


def nf_equal(a: Any, b: Any, *, float_tol: float | None) -> bool:
    if not (isinstance(a, tuple) and isinstance(b, tuple)):
        return a == b
    if len(a) != 3 or len(b) != 3:
        return a == b
    tag_a, type_a, payload_a = a
    tag_b, type_b, payload_b = b
    if tag_a != tag_b or type_a != type_b:
        return False
    if tag_a == "float":
        return _float_eq(payload_a, payload_b, float_tol)
    if tag_a == "complex":
        ra, ia = payload_a
        rb, ib = payload_b
        return _float_eq(ra, rb, float_tol) and _float_eq(ia, ib, float_tol)
    if tag_a == "gen":
        items_a, term_a = payload_a
        items_b, term_b = payload_b
        if len(items_a) != len(items_b):
            return False
        if not all(nf_equal(x, y, float_tol=float_tol) for x, y in zip(items_a, items_b)):
            return False
        return term_a == term_b
    if tag_a in _SEQ_TAGS:
        if len(payload_a) != len(payload_b):
            return False
        return all(nf_equal(x, y, float_tol=float_tol) for x, y in zip(payload_a, payload_b))
    if tag_a == "dict":
        if len(payload_a) != len(payload_b):
            return False
        for (k_a, v_a), (k_b, v_b) in zip(payload_a, payload_b):
            if not nf_equal(k_a, k_b, float_tol=float_tol):
                return False
            if not nf_equal(v_a, v_b, float_tol=float_tol):
                return False
        return True
    if tag_a == "obj":
        if len(payload_a) != len(payload_b):
            return False
        for (name_a, v_a), (name_b, v_b) in zip(payload_a, payload_b):
            if name_a != name_b:
                return False
            if not nf_equal(v_a, v_b, float_tol=float_tol):
                return False
        return True
    if tag_a == "exc":
        if not (isinstance(payload_a, tuple) and isinstance(payload_b, tuple)
                and len(payload_a) == 2 and len(payload_b) == 2):
            return payload_a == payload_b
        qn_a, args_a = payload_a
        qn_b, args_b = payload_b
        if qn_a != qn_b:
            return False
        if len(args_a) != len(args_b):
            return False
        return all(nf_equal(x, y, float_tol=float_tol) for x, y in zip(args_a, args_b))
    return payload_a == payload_b


def compare(old: Observation, new: Observation, *, float_tol: float | None,
            compare_messages: bool) -> DivergenceField | None:
    if old.kind != new.kind:
        return "kind"
    if old.kind == "raise":
        if old.exc_type != new.exc_type:
            return "exc_type"
        if compare_messages and old.exc_msg != new.exc_msg:
            return "message"
    if old.kind == "return":
        if not nf_equal(old.value_nf, new.value_nf, float_tol=float_tol):
            return "value"
    if old.kind in ("return", "raise"):
        if not nf_equal(old.mutated_nf, new.mutated_nf, float_tol=float_tol):
            return "mutation"
    return None

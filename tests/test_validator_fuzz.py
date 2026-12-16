"""Regression bar for the strategy validator fuzzer. See docs/CONTRACTS.md section 5."""
from __future__ import annotations

import time

from tools.validator_fuzz import (
    CEILING,
    FIXED,
    LEGIT,
    run_ceiling,
    OVER_BYTES,
    classify_payload,
    generate_cases,
    run_cases,
)


ALLOWED = {
    "rejected_validate",
    "rejected_eval",
    "rejected_draw",
    "ok",
    "TIMEOUT",
    "OVER_100MB",
    "CRASH",
}


def test_validator_fuzz_bar_has_no_resource_failures():
    cases = FIXED + LEGIT + generate_cases(50, seed=1234)
    started = time.monotonic()
    results = run_cases(cases, workers=4)
    elapsed = time.monotonic() - started

    assert len(results) == len(cases)
    assert elapsed < 60, f"fuzzer regression bar took {elapsed:.1f}s"
    assert all(result.status in ALLOWED for result in results)

    failures = [
        f"{result.status}: {result.expr} ({result.detail})"
        for result in results
        if result.status in ("TIMEOUT", "OVER_100MB", "CRASH")
    ]
    assert not failures, "\n".join(failures)

    for result in results[:len(FIXED)]:
        assert result.status.startswith("rejected_"), f"{result.status}: {result.expr} ({result.detail})"
    for result in results[len(FIXED):len(FIXED) + len(LEGIT)]:
        assert result.status == "ok", f"{result.status}: {result.expr} ({result.detail})"


def test_known_ceiling_cases_end_in_rejection_within_ceiling_timeout():
    results, bad = run_ceiling(workers=2)
    assert len(results) == len(CEILING)
    assert not bad, [f"{r.status}: {r.expr[:80]} ({r.detail})" for r in results]


def test_classify_payload_maps_child_statuses():
    expr = "st.just(1)"
    cases = [
        ({"status": "rejected_validate", "detail": "bad expr", "peak": 10}, "rejected_validate"),
        ({"status": "rejected_eval", "detail": "bad eval", "peak": 10}, "rejected_eval"),
        ({"status": "rejected_draw", "detail": "Unsatisfiable: ...", "peak": 10}, "rejected_draw"),
        ({"status": "ok", "detail": "", "peak": 10}, "ok"),
        ({"status": "over_100mb", "detail": "MemoryError: ", "peak": 10}, "OVER_100MB"),
        ({"status": "crash", "detail": "RecursionError: maximum recursion depth", "peak": 10}, "CRASH"),
        ({"status": "crash", "detail": "SystemError: <built-in function error>", "peak": 10}, "CRASH"),
        ({"status": "crash", "detail": "KeyboardInterrupt: ", "peak": 10}, "CRASH"),
        ({"status": "rejected_validate", "detail": "TypeError: bad type", "peak": 10}, "rejected_validate"),
        ({"status": "rejected_eval", "detail": "ValueError: bad value", "peak": 10}, "rejected_eval"),
        ({"status": "rejected_draw", "detail": "AttributeError: missing", "peak": 10}, "rejected_draw"),
        ({"status": "ok", "detail": "", "peak": OVER_BYTES + 1}, "OVER_100MB"),
    ]
    for payload, expected in cases:
        result = classify_payload(expr, payload)
        assert result.status == expected, f"{payload} -> {result.status}, want {expected}"
        assert result.expr == expr

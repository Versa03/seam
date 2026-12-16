"""Tests for seam_diff/receipt.py (CONTRACTS section 8). Synthetic data only."""
from __future__ import annotations

import ast
import copy
import datetime
import importlib
import ipaddress
import json
import re
import sys
import uuid
from decimal import Decimal
from fractions import Fraction
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import pytest

from seam_diff.codec import canon_repr, encode
from seam_diff.model import (
    DISCLAIMER,
    REASON_TEXT,
    SCHEMA,
    TOOL_VERSION,
    Config,
    Coverage,
    Divergence,
    FunctionPair,
    FunctionResult,
    Observation,
    PurityFlag,
    PurityReport,
    Reason,
    Receipt,
    ResourceProfile,
    ScalingPoint,
    ScalingProbe,
    Span,
    Strategy,
    UnreachedBranch,
    Verdict,
)
from seam_diff.receipt import (
    MARKER,
    ReceiptValidationError,
    from_json,
    pytest_snippet,
    receipt_from_dict,
    to_dict,
    to_json,
    to_markdown,
    validate_receipt_dict,
    validate_receipt_json,
)

NF_MARKER = "nf-payload-marker"
REPO_ROOT = Path(__file__).resolve().parents[1]
UNSET = object()


def _encode_call(args_repr: tuple[str, ...], kwargs_repr: dict[str, str]) -> Any:
    """args_encoded as the contract defines it: encode(((args...), {kwargs...}))."""
    try:
        args = tuple(ast.literal_eval(arg) for arg in args_repr)
        kwargs = {key: ast.literal_eval(value) for key, value in kwargs_repr.items()}
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return None
    return encode((args, kwargs))


def make_pair(
    fid: str = "textkit/slug.py::slugify",
    *,
    qualname: str | None = None,
    path: str | None = None,
    status: str = "modified",
    callable_kind: str = "function",
    queued_via: str | None = None,
) -> FunctionPair:
    if path is None:
        path = fid.split("::", 1)[0]
    if qualname is None:
        qualname = fid.split("::", 1)[1]
    return FunctionPair(
        id=fid,
        path=path,
        old_path=path,
        qualname=qualname,
        old_src="def f():\n    pass\n",
        new_src="def f():\n    pass\n",
        old_span=Span(1, 2),
        new_span=Span(1, 2),
        status=status,
        signature_compat="same",
        callable_kind=callable_kind,
        complexity=2,
        queued_via=queued_via,
    )


def obs_return(value_repr: str | None, *, mutated_repr: str | None = None) -> Observation:
    return Observation(
        kind="return",
        value_nf=("str", "builtins.str", NF_MARKER),
        value_repr=value_repr,
        mutated_nf=("tuple", "builtins.tuple", NF_MARKER),
        mutated_repr=mutated_repr,
        duration_ms=12.345,
    )


def obs_raise(exc_type: str | None, exc_msg: str | None = None, *, mutated_repr: str | None = None) -> Observation:
    return Observation(
        kind="raise",
        exc_type=exc_type,
        exc_msg=exc_msg,
        mutated_nf=("tuple", "builtins.tuple", NF_MARKER),
        mutated_repr=mutated_repr,
        duration_ms=4.5,
    )


def obs_simple(kind: str, *, io_event: str | None = None) -> Observation:
    return Observation(kind=kind, io_event=io_event, duration_ms=99.0)


def make_divergence_result(
    fid: str = "textkit/slug.py::slugify",
    *,
    qualname: str | None = None,
    path: str | None = None,
    callable_kind: str = "function",
    args_repr: tuple[str, ...] = ("'A  b'",),
    kwargs_repr: dict[str, str] | None = None,
    old: Observation | None = None,
    new: Observation | None = None,
    field: str = "value",
    shrunk: bool = True,
    strategy: Strategy | None = None,
    coverage: Coverage | None = None,
    purity: PurityReport | None = None,
    repro: str | None = None,
    elapsed_s: float = 6.23456,
    args_encoded: Any = UNSET,
) -> FunctionResult:
    if old is None:
        old = obs_return("'a-b'")
    if new is None:
        new = obs_return("'a--b'")
    if strategy is None:
        strategy = Strategy(
            source="mixed",
            expr="s=st.text(alphabet='ab -', max_size=20)",
            model="fast-model",
            rounds=2,
        )
    if coverage is None:
        coverage = Coverage(
            old_branch_pct=88.0,
            new_branch_pct=91.0,
            old_unreached=(UnreachedBranch(line=17, cond="if not s:"),),
            tests_branch_pct=81.0,
        )
    if purity is None:
        purity = PurityReport(
            static_flags=(PurityFlag(code=Reason.IO_STATIC, side="old", line=4, detail="calls open()"),),
            pure=False,
        )
    if kwargs_repr is None:
        kwargs_repr = {}
    if repro is None:
        repro = f"seam repro --receipt receipt.json --fn {fid}"
    if args_encoded is UNSET:
        args_encoded = _encode_call(tuple(args_repr), dict(kwargs_repr))
    div = Divergence(
        args_repr=tuple(args_repr),
        kwargs_repr=dict(kwargs_repr),
        args_encoded=args_encoded,
        field=field,  # type: ignore[arg-type]
        old=old,
        new=new,
        shrunk=shrunk,
    )
    return FunctionResult(
        pair=make_pair(fid, qualname=qualname, path=path, callable_kind=callable_kind),
        verdict=Verdict.DIVERGENCE,
        inputs_run=137,
        inputs_rejected=12,
        inconclusive=1,
        coverage=coverage,
        strategy=strategy,
        divergence=div,
        purity=purity,
        repro=repro,
        elapsed_s=elapsed_s,
    )


def make_no_div_result(
    fid: str = "textkit/wrap.py::fill",
    *,
    inputs_run: int = 500,
    inputs_rejected: int = 12,
    inconclusive: int = 2,
    coverage: Coverage | None = None,
    strategy: Strategy | None = None,
    purity: PurityReport | None = None,
    resources: ResourceProfile | None = None,
    elapsed_s: float = 2.3456,
) -> FunctionResult:
    if coverage is None:
        coverage = Coverage(
            old_branch_pct=94.0,
            new_branch_pct=94.0,
            old_unreached=tuple(
                UnreachedBranch(line=41 + i, cond=f"if width < {i}:") for i in range(7)
            ),
            tests_branch_pct=77.7,
        )
    if strategy is None:
        strategy = Strategy(source="from_type", expr="s=st.text(max_size=20)", model=None, rounds=0)
    return FunctionResult(
        pair=make_pair(fid),
        verdict=Verdict.NO_DIVERGENCE_FOUND,
        inputs_run=inputs_run,
        inputs_rejected=inputs_rejected,
        inconclusive=inconclusive,
        coverage=coverage,
        strategy=strategy,
        purity=purity if purity is not None else PurityReport(),
        resources=resources,
        elapsed_s=elapsed_s,
    )


def make_unver_result(
    fid: str,
    reason: Reason,
    *,
    detail: str | None = None,
    coverage: Coverage | None = None,
    inputs_run: int = 0,
    purity: PurityReport | None = None,
    elapsed_s: float = 0.1234,
) -> FunctionResult:
    return FunctionResult(
        pair=make_pair(fid),
        verdict=Verdict.UNVERIFIABLE,
        reason=reason,
        detail=detail,
        inputs_run=inputs_run,
        coverage=coverage,
        purity=purity,
        elapsed_s=elapsed_s,
    )


def make_skipped_result(fid: str = "textkit/same.py::unchanged") -> FunctionResult:
    return FunctionResult(pair=make_pair(fid, status="skipped"), verdict=None, elapsed_s=0.0)


def make_receipt(
    results: list[FunctionResult],
    *,
    seed: int = 1729,
    started_at: str = "2026-12-18T15:02:11Z",
    elapsed_s: float = 41.04,
    config: Config | None = None,
) -> Receipt:
    return Receipt(
        repo="owner/name",
        base_sha="abc1234567890abcdef1234567890abcdef12345",
        head_sha="def5678901234abcdef5678901234abcdef56789",
        seed=seed,
        config=config if config is not None else Config(),
        results=tuple(results),
        started_at=started_at,
        elapsed_s=elapsed_s,
    )


def full_receipt() -> Receipt:
    io_flag = PurityFlag(code=Reason.IO_STATIC, side="old", line=4, detail="calls open()")
    results = [
        make_skipped_result("textkit/same.py::unchanged"),
        make_divergence_result("textkit/slug.py::slugify"),
        make_no_div_result("textkit/wrap.py::fill"),
        make_unver_result(
            "textkit/io.py::load_words",
            Reason.IO_STATIC,
            detail="old line 4: calls open()",
            purity=PurityReport(static_flags=(io_flag,), pure=False),
        ),
        make_unver_result(
            "textkit/nondet.py::hashy",
            Reason.NONDETERMINISTIC,
            detail="old vs old differed",
        ),
        make_unver_result(
            "textkit/sparse.py::few",
            Reason.INSUFFICIENT_INPUTS,
            coverage=Coverage(old_branch_pct=42.26, new_branch_pct=None, old_unreached=(), tests_branch_pct=None),
            inputs_run=50,
            elapsed_s=1.2,
        ),
    ]
    return make_receipt(results)


# --------------------------------------------------------------------------- JSON


def test_to_json_ignores_started_at_and_elapsed_s() -> None:
    results = full_receipt().results
    r1 = make_receipt(list(results), started_at="2026-12-18T15:02:11Z", elapsed_s=41.04)
    r2 = make_receipt(list(results), started_at="2027-01-02T03:04:05Z", elapsed_s=987.654)
    t1, t2 = to_json(r1), to_json(r2)
    assert t1 != t2

    def strip(data: dict) -> dict:
        data = dict(data)
        data.pop("started_at")
        data.pop("elapsed_s")
        return data

    assert strip(json.loads(t1)) == strip(json.loads(t2))
    pattern = re.compile(r'^  "(?:started_at|elapsed_s)": .*\n', re.M)
    assert pattern.sub("", t1) == pattern.sub("", t2)


def test_to_json_is_sorted_and_matches_contract_shape() -> None:
    receipt = full_receipt()
    text = to_json(receipt)
    assert text.endswith("\n")
    data = json.loads(text)
    assert text == json.dumps(data, indent=2, sort_keys=True, ensure_ascii=True) + "\n"

    def check_sorted(obj: object) -> None:
        if isinstance(obj, dict):
            assert list(obj.keys()) == sorted(obj.keys())
            for value in obj.values():
                check_sorted(value)
        elif isinstance(obj, list):
            for value in obj:
                check_sorted(value)

    check_sorted(data)

    assert data["schema"] == SCHEMA == "seam/v1"
    assert data["tool_version"] == TOOL_VERSION == "0.1.0"
    assert data["repo"] == "owner/name"
    assert data["base_sha"].startswith("abc1234")
    assert data["head_sha"].startswith("def5678")
    assert data["seed"] == 1729
    assert data["config"] == Config().public()
    assert data["totals"] == {
        "divergence": 1,
        "no_divergence_found": 1,
        "unverifiable": 3,
        "skipped": 1,
    }
    assert data["started_at"] == "2026-12-18T15:02:11Z"
    assert data["elapsed_s"] == 41.04

    ids = [r["id"] for r in data["results"]]
    assert ids == sorted(ids)

    by_id = {r["id"]: r for r in data["results"]}
    slug = by_id["textkit/slug.py::slugify"]
    assert slug["path"] == "textkit/slug.py"
    assert slug["qualname"] == "slugify"
    assert set(slug.keys()) == {
        "id",
        "path",
        "old_path",
        "qualname",
        "status",
        "verdict",
        "reason",
        "detail",
        "inputs_run",
        "inputs_rejected",
        "inconclusive",
        "coverage",
        "strategy",
        "divergence",
        "repro",
        "elapsed_s",
        "queued_via",
        "resources",
        "purity_flags",
    }
    assert slug["status"] == "modified"
    assert slug["verdict"] == "DIVERGENCE"
    assert slug["reason"] is None
    assert slug["detail"] is None
    assert (slug["inputs_run"], slug["inputs_rejected"], slug["inconclusive"]) == (137, 12, 1)
    assert slug["coverage"] == {
        "old_branch_pct": 88.0,
        "new_branch_pct": 91.0,
        "old_unreached": [{"line": 17, "cond": "if not s:"}],
        "tests_branch_pct": 81.0,
    }
    assert slug["strategy"] == {
        "source": "mixed",
        "expr": "s=st.text(alphabet='ab -', max_size=20)",
        "model": "fast-model",
        "rounds": 2,
        "rejection_rate": None,
        "cache_key": None,
    }
    assert slug["repro"] == "seam repro --receipt receipt.json --fn textkit/slug.py::slugify"
    assert slug["elapsed_s"] == 6.235
    assert slug["queued_via"] is None
    assert slug["resources"] is None
    assert slug["purity_flags"] == [
        {"code": "io_static", "side": "old", "line": 4, "detail": "calls open()"}
    ]

    div = slug["divergence"]
    assert set(div.keys()) == {
        "args_repr",
        "kwargs_repr",
        "args_encoded",
        "field",
        "old",
        "new",
        "shrunk",
    }
    assert isinstance(div["args_repr"], list) and div["args_repr"] == ["'A  b'"]
    assert isinstance(div["kwargs_repr"], dict) and div["kwargs_repr"] == {}
    assert div["args_encoded"] == encode((("A  b",), {}))
    assert div["field"] == "value"
    assert div["shrunk"] is True
    obs_keys = {"kind", "value_repr", "exc_type", "exc_msg", "mutated_repr", "io_event"}
    assert set(div["old"].keys()) == obs_keys
    assert set(div["new"].keys()) == obs_keys
    assert div["old"]["kind"] == "return" and div["old"]["value_repr"] == "'a-b'"
    assert div["new"]["kind"] == "return" and div["new"]["value_repr"] == "'a--b'"

    load_words = by_id["textkit/io.py::load_words"]
    assert load_words["verdict"] == "UNVERIFIABLE"
    assert load_words["reason"] == "io_static"
    assert load_words["detail"] == "old line 4: calls open()"
    assert load_words["coverage"] is None
    assert load_words["strategy"] is None
    assert load_words["divergence"] is None
    assert load_words["purity_flags"] == [
        {"code": "io_static", "side": "old", "line": 4, "detail": "calls open()"}
    ]
    assert by_id["textkit/nondet.py::hashy"]["reason"] == "nondeterministic"
    few = by_id["textkit/sparse.py::few"]
    assert few["reason"] == "insufficient_inputs"
    assert few["inputs_run"] == 50
    assert few["coverage"]["old_branch_pct"] == 42.3
    assert few["coverage"]["new_branch_pct"] is None

    skipped = by_id["textkit/same.py::unchanged"]
    assert skipped["status"] == "skipped"
    assert skipped["verdict"] is None
    assert skipped["reason"] is None
    assert skipped["coverage"] is None
    assert skipped["strategy"] is None
    assert skipped["divergence"] is None
    assert skipped["purity_flags"] == []

    for token in ("value_nf", "mutated_nf", "duration_ms", NF_MARKER):
        assert token not in text


def test_to_json_rounds_percentages_and_seconds() -> None:
    div = make_divergence_result(
        coverage=Coverage(
            old_branch_pct=88.456,
            new_branch_pct=91.06,
            old_unreached=(),
            tests_branch_pct=66.6666,
        ),
        elapsed_s=6.23456,
    )
    receipt = make_receipt([div], elapsed_s=12.34567)
    data = to_dict(receipt)
    result = data["results"][0]
    assert result["coverage"] == {
        "old_branch_pct": 88.5,
        "new_branch_pct": 91.1,
        "old_unreached": [],
        "tests_branch_pct": 66.7,
    }
    assert result["elapsed_s"] == 6.235
    assert data["elapsed_s"] == 12.346


def test_from_json_round_trip_and_schema_check() -> None:
    receipt = full_receipt()
    text = to_json(receipt)
    parsed = from_json(text)
    assert parsed == json.loads(text)
    assert parsed == to_dict(receipt)
    assert parsed["schema"] == SCHEMA

    with pytest.raises(ValueError):
        from_json(json.dumps({"schema": "seam/v2"}))
    with pytest.raises(ValueError):
        from_json("{}")
    with pytest.raises(ValueError):
        from_json("[]")
    with pytest.raises(ValueError):
        from_json("not json")


# ----------------------------------------------------------------------- Markdown


def test_markdown_header_totals_table_order_and_labels() -> None:
    receipt = make_receipt(
        [
            make_skipped_result("textkit/same.py::unchanged"),
            make_no_div_result("textkit/wrap.py::fill"),
            make_unver_result("textkit/z.py::z", Reason.NO_STRATEGY, detail="no plan"),
            make_divergence_result("textkit/slug.py::slugify"),
            make_unver_result(
                "textkit/io.py::load_words",
                Reason.IO_STATIC,
                purity=PurityReport(
                    static_flags=(PurityFlag(code=Reason.IO_STATIC, side="old", line=4, detail="calls open()"),),
                    pure=False,
                ),
            ),
            make_no_div_result("textkit/alpha.py::A"),
            make_divergence_result("textkit/aaa.py::first"),
        ],
        elapsed_s=41.04,
    )
    md = to_markdown(receipt)
    lines = md.splitlines()
    assert lines[0] == "<!-- seam:v1 -->"
    assert lines[1] == "## Behavior Receipt · `abc1234` → `def5678`"
    assert "**2 divergences** · 2 no divergence found · 2 unverifiable · 1 skipped · 41 s" in md
    assert "| Function | Verdict | Inputs | Branch cov (old→new) |" in md
    assert "|---|---|---|---|" in md

    row_lines = [line for line in lines if line.startswith("| `")]
    ids = [re.match(r"\| `([^`]+)`", line).group(1) for line in row_lines]  # type: ignore[union-attr]
    assert ids == [
        "textkit/aaa.py::first",
        "textkit/slug.py::slugify",
        "textkit/io.py::load_words",
        "textkit/z.py::z",
        "textkit/alpha.py::A",
        "textkit/wrap.py::fill",
        "textkit/same.py::unchanged",
    ]

    rows = {re.match(r"\| `([^`]+)`", line).group(1): line for line in row_lines}  # type: ignore[union-attr]
    assert rows["textkit/slug.py::slugify"] == (
        "| `textkit/slug.py::slugify` | 🔴 DIVERGENCE | 137 | 88% → 91% |"
    )
    assert rows["textkit/wrap.py::fill"] == (
        "| `textkit/wrap.py::fill` | 🟢 NO DIVERGENCE FOUND | 500 | 94% → 94% |"
    )
    assert rows["textkit/io.py::load_words"] == (
        "| `textkit/io.py::load_words` | ⚪ UNVERIFIABLE: Calls file, network, or process APIs. |  |  |"
    )
    assert rows["textkit/z.py::z"] == (
        "| `textkit/z.py::z` | ⚪ UNVERIFIABLE: Could not generate valid inputs. |  |  |"
    )
    assert rows["textkit/same.py::unchanged"] == (
        "| `textkit/same.py::unchanged` | ➖ SKIPPED |  |  |"
    )

    assert md.count(DISCLAIMER) == 1
    assert f"\n---\n{DISCLAIMER}\nSeed 1729 · seam 0.1.0\n" in md


def test_markdown_details_expanded_for_divergence_and_collapsed_for_others() -> None:
    receipt = make_receipt([make_no_div_result(), make_divergence_result(), make_skipped_result(),
                            make_unver_result("textkit/io.py::load_words", Reason.IO_STATIC,
                                              purity=full_receipt().results[3].purity)])
    md = to_markdown(receipt)

    assert md.count("<details open>") == 1
    assert md.count("<details>") == 3

    assert "<details open><summary>🔴 <code>slugify</code>: returns differ</summary>" in md
    assert "Input: `slugify('A  b')`" in md
    assert "Old: returns `'a-b'`" in md
    assert "New: returns `'a--b'`" in md
    assert "Field: `value`" in md
    assert "Strategy: `s=st.text(alphabet='ab -', max_size=20)` (fast-model, 2 rounds)" in md
    assert "Repro: `seam repro --receipt receipt.json --fn textkit/slug.py::slugify`" in md
    expected_snippet = (
        "from textkit.slug import slugify\n\n\n"
        "def test_slugify_keeps_old_behavior():\n"
        "    _seam_result = slugify('A  b')\n"
        "    assert _seam_result == 'a-b'"
    )
    assert "```python\n" + expected_snippet + "\n```" in md

    assert "<details><summary>🟢 <code>fill</code>: 500 inputs, 94% branches</summary>" in md
    assert "Inputs: 500 run, 12 rejected, 2 inconclusive" in md
    assert "Branch coverage: 94% old → 94% new" in md
    assert "Tests branch coverage: 77.7%" in md
    assert "Unreached branch: line 41 `if width < 0:`" in md
    assert "Unreached branch: line 45 `if width < 4:`" in md
    assert "line 46" not in md
    assert "line 47" not in md
    fill_start = md.index("<details><summary>🟢 <code>fill</code>")
    fill_block = md[fill_start : md.index("</details>", fill_start)]
    assert fill_block.index("line 41") < fill_block.index("line 42")
    assert "line 45" in fill_block
    assert "line 46" not in fill_block
    assert "line 47" not in fill_block

    assert (
        "<details><summary>⚪ <code>load_words</code>: Calls file, network, or process APIs.</summary>" in md
    )
    assert "Reason: `io_static`: Calls file, network, or process APIs." in md

    assert "<details><summary>➖ <code>unchanged</code>: skipped</summary>" in md
    assert "Unchanged function; not run." in md

    open_pos = md.index("<details open>")
    first_close = md.index("</details>", open_pos)
    detail = md[open_pos:first_close]
    for expected in ("Input:", "Old:", "New:", "Field:", "Strategy:", "Repro:", "```python"):
        assert expected in detail


def test_markdown_totals_singular() -> None:
    md = to_markdown(make_receipt([make_divergence_result()], elapsed_s=41.0))
    assert "**1 divergence** · 0 no divergence found · 0 unverifiable · 0 skipped · 41 s" in md


def test_markdown_input_form_uses_args_and_kwargs() -> None:
    result = make_divergence_result(
        args_repr=("'A  b'", "2"),
        kwargs_repr={"sep": "'-'"},
        old=obs_return("'a-b'"),
        new=obs_return("'a--b'"),
    )
    md = to_markdown(make_receipt([result]))
    assert "Input: `slugify('A  b', 2, sep='-')`" in md
    assert "_seam_result = slugify('A  b', 2, sep='-')" in md
    assert "assert _seam_result == 'a-b'" in md


def test_markdown_observation_lines_for_raise_timeout_crash_and_mutation() -> None:
    raise_result = make_divergence_result(
        "textkit/exc.py::check",
        old=obs_raise("builtins.ValueError", "bad input"),
        new=obs_return("None"),
        field="kind",
    )
    msg_result = make_divergence_result(
        "textkit/exc.py::check_msg",
        old=obs_raise("builtins.ValueError", "old message"),
        new=obs_raise("builtins.ValueError", "new message"),
        field="message",
    )
    timeout_result = make_divergence_result(
        "textkit/loop.py::spin",
        old=obs_simple("timeout"),
        new=obs_simple("crash"),
        field="kind",
    )
    mutation_result = make_divergence_result(
        "textkit/mut.py::append_item",
        old=obs_return("'a-b'", mutated_repr="(['x'], {})"),
        new=obs_return("'a-b'", mutated_repr="(['y'], {})"),
        field="mutation",
    )
    md = to_markdown(make_receipt([raise_result, msg_result, timeout_result, mutation_result]))
    assert "Old: raises `ValueError`" in md
    assert "New: returns `None`" in md
    assert "Old: raises `ValueError: old message`" in md
    assert "New: raises `ValueError: new message`" in md
    assert "Old: timed out" in md
    assert "New: crashed" in md
    assert "Old args after call: `(['x'], {})`" in md
    assert "New args after call: `(['y'], {})`" in md
    assert "<summary>🔴 <code>check</code>: outcome differs</summary>" in md
    assert "<summary>🔴 <code>check_msg</code>: exception messages differ</summary>" in md
    assert "<summary>🔴 <code>append_item</code>: argument mutation differs</summary>" in md
    # A timeout/crash old observation cannot produce a literal-based snippet.
    assert md.count("```python") == 3


def test_markdown_cuts_values_at_200_characters() -> None:
    long_x = "x" * 500
    long_y = "y" * 500
    result = make_divergence_result(
        old=Observation(kind="return", value_nf=("str", "builtins.str", NF_MARKER), value_repr=long_x),
        new=Observation(kind="return", value_nf=("str", "builtins.str", NF_MARKER), value_repr=long_y),
    )
    md = to_markdown(make_receipt([result]))
    assert "Old: returns `" + "x" * 200 + "…`" in md
    assert "New: returns `" + "y" * 200 + "…`" in md
    assert "x" * 201 not in md
    assert "y" * 201 not in md
    assert long_x not in md
    assert long_y not in md
    # A plain 500-character string is not a Python literal, so no snippet is emitted.
    assert "```python" not in md


def test_markdown_cuts_long_literal_but_keeps_snippet_compilable() -> None:
    long_value = "z" * 500
    literal = repr(long_value)
    result = make_divergence_result(old=obs_return(literal), new=obs_return(repr("q" * 500)))
    md = to_markdown(make_receipt([result]))
    assert "Old: returns `" + literal[:200] + "…`" in md
    assert "z" * 201 not in md
    assert "q" * 201 not in md
    match = re.search(r"```python\n(.*?)\n```", md, re.S)
    assert match is not None
    snippet = match.group(1)
    compile(snippet, "<markdown-snippet>", "exec")
    # The chunked literal still evaluates to the full old value.
    assert ast.literal_eval(snippet.split(" == ", 1)[1]) == long_value


def test_markdown_cuts_long_input_and_detail_values() -> None:
    long_arg = "'" + "a" * 300 + "'"
    long_kw = "'" + "b" * 300 + "'"
    result = make_divergence_result(
        "textkit/big.py::fn",
        args_repr=(long_arg,),
        kwargs_repr={"sep": long_kw},
        old=obs_return("'a-b'"),
        new=obs_return("'a--b'"),
        elapsed_s=1.0,
    )
    unver = make_unver_result("textkit/big.py::other", Reason.NO_STRATEGY, detail="d" * 500)
    md = to_markdown(make_receipt([result, unver]))
    assert "a" * 201 not in md
    assert "b" * 201 not in md
    assert "d" * 201 not in md
    assert "…" in md


def test_markdown_table_only_above_30_results() -> None:
    results_31 = [make_no_div_result(f"pkg/mod_{i:02d}.py::fn_{i:02d}") for i in range(31)]
    md31 = to_markdown(make_receipt(results_31))
    assert "<details" not in md31
    assert md31.count("| `pkg/") == 31
    assert md31.count(DISCLAIMER) == 1
    assert md31.startswith("<!-- seam:v1 -->\n")
    assert "Seed 1729 · seam 0.1.0\n" in md31

    results_30 = [make_no_div_result(f"pkg/mod_{i:02d}.py::fn_{i:02d}") for i in range(30)]
    md30 = to_markdown(make_receipt(results_30))
    assert md30.count("<details>") == 30


def test_markdown_body_under_60000_with_500_results() -> None:
    results = []
    for i in range(500):
        fid = f"pkg/mod_{i:03d}.py::fn_{i:03d}"
        if i % 5 == 0:
            results.append(
                make_divergence_result(
                    fid,
                    old=obs_return(f"'{i}'"),
                    new=obs_return(f"'{i + 1}'"),
                    strategy=Strategy(source="from_type", expr="x=st.integers()", model=None, rounds=0),
                    coverage=Coverage(old_branch_pct=90.0, new_branch_pct=92.0),
                )
            )
        elif i % 5 == 1:
            results.append(make_unver_result(fid, Reason.IO_STATIC, detail="calls open()"))
        else:
            results.append(make_no_div_result(fid))
    md = to_markdown(make_receipt(results))
    assert len(md) < 60_000
    assert md.count(DISCLAIMER) == 1
    assert "<details" not in md
    assert md.count("| `pkg/") == 500
    assert md.startswith("<!-- seam:v1 -->\n")
    assert "Seed 1729 · seam 0.1.0\n" in md


def test_markdown_truncates_details_first_when_body_is_too_long() -> None:
    long_arg = "'" + "a" * 199 + "'"
    results = []
    for i in range(30):
        results.append(
            make_divergence_result(
                f"pkg/mod_{i:02d}.py::fn_{i:02d}",
                args_repr=tuple(long_arg for _ in range(20)),
                old=obs_return(f"'{i}'"),
                new=obs_return(f"'{i + 1}'"),
                strategy=Strategy(source="from_type", expr="arg=st.text()", model=None, rounds=0),
                coverage=Coverage(old_branch_pct=90.0, new_branch_pct=92.0),
            )
        )
    md = to_markdown(make_receipt(results))
    assert len(md) < 60_000
    assert md.count(DISCLAIMER) == 1
    assert md.startswith("<!-- seam:v1 -->\n")
    assert "Seed 1729 · seam 0.1.0\n" in md
    # All 30 table rows stay; some detail blocks are dropped from the end.
    assert md.count("| `pkg/") == 30
    assert 0 < md.count("<details open>") < 30
    assert "<code>fn_00</code>" in md


def test_markdown_handles_empty_receipt() -> None:
    md = to_markdown(make_receipt([]))
    assert md.startswith("<!-- seam:v1 -->\n")
    assert md.count(DISCLAIMER) == 1
    assert md.count("| `") == 0
    assert "**0 divergences** · 0 no divergence found · 0 unverifiable · 0 skipped" in md


# ------------------------------------------------------------------ pytest_snippet


def test_pytest_snippet_return_compiles_and_matches_spec() -> None:
    result = make_divergence_result()
    snippet = pytest_snippet(result)
    expected = (
        "from textkit.slug import slugify\n\n\n"
        "def test_slugify_keeps_old_behavior():\n"
        "    _seam_result = slugify('A  b')\n"
        "    assert _seam_result == 'a-b'"
    )
    assert snippet == expected
    compile(snippet, "<snippet>", "exec")

    with_kwargs = make_divergence_result(
        "textkit/slug.py::slugify", args_repr=("'A  b'",), kwargs_repr={"sep": "'-'"}
    )
    snippet_kwargs = pytest_snippet(with_kwargs)
    assert snippet_kwargs is not None
    assert "from textkit.slug import slugify" in snippet_kwargs
    assert "_seam_result = slugify('A  b', sep='-')" in snippet_kwargs
    assert "assert _seam_result == 'a-b'" in snippet_kwargs
    compile(snippet_kwargs, "<snippet>", "exec")

    src_result = make_divergence_result("src/pkg/mod.py::slugify", path="src/pkg/mod.py", qualname="slugify")
    snippet_src = pytest_snippet(src_result)
    assert snippet_src is not None
    assert snippet_src.startswith("from pkg.mod import slugify\n")
    compile(snippet_src, "<snippet>", "exec")

    init_result = make_divergence_result("pkg/__init__.py::slugify", path="pkg/__init__.py", qualname="slugify")
    snippet_init = pytest_snippet(init_result)
    assert snippet_init is not None
    assert snippet_init.startswith("from pkg import slugify\n")
    compile(snippet_init, "<snippet>", "exec")


def test_pytest_snippet_raise_compiles() -> None:
    result = make_divergence_result(
        old=obs_raise("builtins.ValueError", "bad input"),
        new=obs_return("None"),
        field="kind",
    )
    snippet = pytest_snippet(result)
    assert snippet is not None
    assert "import pytest" in snippet
    assert "from textkit.slug import slugify" in snippet
    assert "def test_slugify_keeps_old_behavior():" in snippet
    assert "with pytest.raises(ValueError) as exc_info:" in snippet
    assert "slugify('A  b')" in snippet
    compile(snippet, "<snippet>", "exec")

    # A raise snippet needs no literal old value_repr.
    non_literal_raise = make_divergence_result(
        old=obs_raise("custom.ModError", "boom"),
        new=obs_return("None"),
        field="kind",
    )
    snippet2 = pytest_snippet(non_literal_raise)
    assert snippet2 is not None
    assert "from custom import ModError" in snippet2
    assert "with pytest.raises(ModError) as exc_info:" in snippet2
    compile(snippet2, "<snippet>", "exec")


def test_pytest_snippet_returns_none_when_not_applicable() -> None:
    method = make_divergence_result("textkit/m.py::Cls.m", qualname="Cls.m", callable_kind="method")
    assert pytest_snippet(method) is None

    method_bare_name = make_divergence_result("textkit/m.py::m", qualname="m", callable_kind="method")
    assert pytest_snippet(method_bare_name) is None

    static = make_divergence_result("textkit/m.py::Cls.m", qualname="Cls.m", callable_kind="staticmethod")
    snippet = pytest_snippet(static)
    assert snippet is not None
    assert snippet.startswith("from textkit.m import Cls\n")
    assert "def test_m_keeps_old_behavior():" in snippet
    assert "_seam_result = Cls.m('A  b')" in snippet
    assert "assert _seam_result == 'a-b'" in snippet
    compile(snippet, "<snippet>", "exec")

    dotted = make_divergence_result("textkit/m.py::Cls.m", qualname="Cls.m", callable_kind="function")
    assert pytest_snippet(dotted) is None

    async_fn = make_divergence_result("textkit/a.py::fetch", qualname="fetch", callable_kind="async")
    assert pytest_snippet(async_fn) is None

    non_literal = make_divergence_result(old=obs_return("SomeObject()"), new=obs_return("None"))
    assert pytest_snippet(non_literal) is None

    no_repr = make_divergence_result(old=obs_return(None), new=obs_return("None"))
    assert pytest_snippet(no_repr) is None

    timeout_old = make_divergence_result(old=obs_simple("timeout"), new=obs_simple("crash"), field="kind")
    assert pytest_snippet(timeout_old) is None

    raise_without_type = make_divergence_result(old=obs_raise(None), new=obs_return("None"), field="kind")
    assert pytest_snippet(raise_without_type) is None

    no_div = make_no_div_result()
    assert pytest_snippet(no_div) is None

    unver = make_unver_result("textkit/io.py::load_words", Reason.IO_STATIC)
    assert pytest_snippet(unver) is None

    skipped = make_skipped_result()
    assert pytest_snippet(skipped) is None


# ------------------------------------------------------- snippet input validation


def test_pytest_snippet_rejects_invalid_identifiers() -> None:
    for path in ("pkg dir/mod.py", "pkg/2mod.py", "pkg/class.py", "pkg/mod-name.py"):
        result = make_divergence_result(f"{path}::slugify", path=path, qualname="slugify")
        assert pytest_snippet(result) is None, path

    bad_key = make_divergence_result(kwargs_repr={"not-a-key": "1"}, args_encoded=None)
    assert pytest_snippet(bad_key) is None

    keyword_key = make_divergence_result(kwargs_repr={"class": "1"}, args_encoded=None)
    assert pytest_snippet(keyword_key) is None

    bad_value = make_divergence_result(kwargs_repr={"sep": "some_name"}, args_encoded=None)
    assert pytest_snippet(bad_value) is None


def test_pytest_snippet_rebuilds_args_from_args_encoded() -> None:
    rebuilt = make_divergence_result(
        args_repr=("not a python literal",),
        kwargs_repr={"sep": "also not a literal"},
        args_encoded=encode((("A  b",), {"sep": "-"})),
        old=obs_return("'a-b'"),
        new=obs_return("'a--b'"),
    )
    snippet = pytest_snippet(rebuilt)
    assert snippet is not None
    assert "_seam_result = slugify('A  b', sep='-')" in snippet
    assert "assert _seam_result == 'a-b'" in snippet
    compile(snippet, "<snippet>", "exec")

    no_encoding = make_divergence_result(
        args_repr=("not a python literal",),
        args_encoded=None,
    )
    assert pytest_snippet(no_encoding) is None

    malformed = make_divergence_result(args_repr=("nope",), args_encoded={"t": "tuple", "v": [{"t": "str", "v": "x"}]})
    assert pytest_snippet(malformed) is None


# ------------------------------------------------------------- exception imports


def test_pytest_snippet_exception_imports() -> None:
    builtin = make_divergence_result(
        old=obs_raise("builtins.ValueError", "bad input"), new=obs_return("None"), field="kind"
    )
    snippet = pytest_snippet(builtin)
    assert snippet is not None
    assert "import pytest" in snippet
    assert "builtins" not in snippet
    assert "with pytest.raises(ValueError) as exc_info:" in snippet
    compile(snippet, "<snippet>", "exec")

    custom = make_divergence_result(
        old=obs_raise("pkg.sub.ModError", "boom"), new=obs_return("None"), field="kind"
    )
    custom_snippet = pytest_snippet(custom)
    assert custom_snippet is not None
    assert "from pkg.sub import ModError" in custom_snippet
    assert "with pytest.raises(ModError) as exc_info:" in custom_snippet
    compile(custom_snippet, "<snippet>", "exec")

    bad_module = make_divergence_result(
        old=obs_raise("pkg.2bad.ModError", "boom"), new=obs_return("None"), field="kind"
    )
    assert pytest_snippet(bad_module) is None

    shadows_fn = make_divergence_result(
        old=obs_raise("pkg.exc.slugify", "boom"), new=obs_return("None"), field="kind"
    )
    assert pytest_snippet(shadows_fn) is None

    keyword_name = make_divergence_result(
        old=obs_raise("pkg.exc.class", "boom"), new=obs_return("None"), field="kind"
    )
    assert pytest_snippet(keyword_name) is None

    unqualified = make_divergence_result(
        old=obs_raise("ModError", "boom"), new=obs_return("None"), field="kind"
    )
    assert pytest_snippet(unqualified) is None


# ---------------------------------------------------- snippets that catch the change


def test_pytest_snippet_message_asserts_the_old_message() -> None:
    result = make_divergence_result(
        "textkit/exc.py::check_msg",
        old=obs_raise("builtins.ValueError", "old message"),
        new=obs_raise("builtins.ValueError", "new message"),
        field="message",
    )
    snippet = pytest_snippet(result)
    assert snippet is not None
    assert "with pytest.raises(ValueError) as exc_info:" in snippet
    assert "    check_msg('A  b')" in snippet
    assert "assert str(exc_info.value) == 'old message'" in snippet
    compile(snippet, "<snippet>", "exec")

    quoted = make_divergence_result(
        "textkit/exc.py::check_msg",
        old=obs_raise("builtins.ValueError", "it's \"bad\"\nnext"),
        new=obs_raise("builtins.ValueError", "other"),
        field="message",
    )
    quoted_snippet = pytest_snippet(quoted)
    assert quoted_snippet is not None
    expected_message = "it's \"bad\"\nnext"
    assert f"assert str(exc_info.value) == {expected_message!r}" in quoted_snippet
    compile(quoted_snippet, "<snippet>", "exec")

    missing_message = make_divergence_result(
        old=obs_raise("builtins.ValueError", None), new=obs_raise("builtins.ValueError", "new"), field="message"
    )
    assert pytest_snippet(missing_message) is None


def test_pytest_snippet_mutation_binds_args_and_asserts_the_old_post_state() -> None:
    result = make_divergence_result(
        "textkit/mut.py::append_item",
        qualname="append_item",
        args_repr=("[]",),
        old=obs_return("[]", mutated_repr="(([1],), {})"),
        new=obs_return("[]", mutated_repr="(([2],), {})"),
        field="mutation",
    )
    snippet = pytest_snippet(result)
    assert snippet is not None
    assert "from textkit.mut import append_item" in snippet
    assert "    arg0 = []" in snippet
    assert "    append_item(arg0)" in snippet
    assert "    assert arg0 == [1]" in snippet
    compile(snippet, "<snippet>", "exec")

    kwargs_result = make_divergence_result(
        "textkit/mut.py::fill_bucket",
        qualname="fill_bucket",
        args_repr=(),
        kwargs_repr={"bucket": "[]"},
        old=obs_return("[]", mutated_repr="((), {'bucket': [1]})"),
        new=obs_return("[]", mutated_repr="((), {'bucket': [2]})"),
        field="mutation",
    )
    kwargs_snippet = pytest_snippet(kwargs_result)
    assert kwargs_snippet is not None
    assert "    kw_bucket = []" in kwargs_snippet
    assert "    fill_bucket(bucket=kw_bucket)" in kwargs_snippet
    assert "    assert kw_bucket == [1]" in kwargs_snippet
    compile(kwargs_snippet, "<snippet>", "exec")

    unparsed = make_divergence_result(
        "textkit/mut.py::append_item",
        qualname="append_item",
        args_repr=("[]",),
        old=obs_return("[]", mutated_repr="SomeList([1])"),
        new=obs_return("[]", mutated_repr="SomeList([2])"),
        field="mutation",
    )
    assert pytest_snippet(unparsed) is None

    raised = make_divergence_result(
        "textkit/mut.py::append_item",
        qualname="append_item",
        args_repr=("[]",),
        old=obs_raise("builtins.ValueError", "boom", mutated_repr="(([1],), {})"),
        new=obs_return("[]", mutated_repr="(([2],), {})"),
        field="mutation",
    )
    assert pytest_snippet(raised) is None

    short_post_state = make_divergence_result(
        "textkit/mut.py::append_item",
        qualname="append_item",
        args_repr=("[]", "[]"),
        old=obs_return("[]", mutated_repr="(([1],), {})"),
        new=obs_return("[]", mutated_repr="(([2],), {})"),
        field="mutation",
    )
    assert pytest_snippet(short_post_state) is None


def test_pytest_snippet_value_adds_type_sign_and_nan_assertions() -> None:
    int_vs_float = make_divergence_result(old=obs_return("1"), new=obs_return("1.0"))
    snippet = pytest_snippet(int_vs_float)
    assert snippet is not None
    assert "assert _seam_result == 1" in snippet
    assert "assert type(_seam_result) is int" in snippet
    compile(snippet, "<snippet>", "exec")

    bool_vs_int = make_divergence_result(old=obs_return("True"), new=obs_return("1"))
    bool_snippet = pytest_snippet(bool_vs_int)
    assert bool_snippet is not None
    assert "assert _seam_result == True" in bool_snippet
    assert "assert type(_seam_result) is bool" in bool_snippet
    compile(bool_snippet, "<snippet>", "exec")

    positive_zero = make_divergence_result(old=obs_return("0.0"), new=obs_return("-0.0"))
    positive_snippet = pytest_snippet(positive_zero)
    assert positive_snippet is not None
    assert "import math" in positive_snippet
    assert "assert math.copysign(1, _seam_result) == 1.0" in positive_snippet
    compile(positive_snippet, "<snippet>", "exec")

    negative_zero = make_divergence_result(old=obs_return("-0.0"), new=obs_return("0.0"))
    negative_snippet = pytest_snippet(negative_zero)
    assert negative_snippet is not None
    assert "assert math.copysign(1, _seam_result) == -1.0" in negative_snippet
    compile(negative_snippet, "<snippet>", "exec")

    nan_old = make_divergence_result(old=obs_return("nan"), new=obs_return("0.0"))
    nan_snippet = pytest_snippet(nan_old)
    assert nan_snippet is not None
    assert "import math" in nan_snippet
    assert "assert math.isnan(_seam_result)" in nan_snippet
    assert "== nan" not in nan_snippet
    compile(nan_snippet, "<snippet>", "exec")

    indistinguishable = make_divergence_result(old=obs_return("(1, 2)"), new=obs_return("(1, 2)"))
    assert pytest_snippet(indistinguishable) is None


def _forget_oldpkg() -> None:
    sys.modules.pop("oldpkg.mod", None)
    sys.modules.pop("oldpkg", None)


def _run_snippet(snippet: str, tmp_path: Path, source: str, monkeypatch: pytest.MonkeyPatch) -> None:
    pkg = tmp_path / "oldpkg"
    pkg.mkdir(exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "mod.py").write_text(source, encoding="utf-8")
    cache = pkg / "__pycache__"
    if cache.exists():
        for cached in cache.iterdir():
            cached.unlink()
        cache.rmdir()
    monkeypatch.syspath_prepend(str(tmp_path))
    _forget_oldpkg()
    importlib.invalidate_caches()
    namespace: dict[str, Any] = {}
    exec(compile(snippet, "<snippet>", "exec"), namespace)
    tests = [value for name, value in namespace.items() if name.startswith("test_") and callable(value)]
    assert len(tests) == 1
    tests[0]()


def _assert_snippet_switches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    snippet: str | None,
    old_src: str,
    new_src: str,
) -> None:
    assert snippet is not None
    _run_snippet(snippet, tmp_path, old_src, monkeypatch)
    with pytest.raises(AssertionError):
        _run_snippet(snippet, tmp_path, new_src, monkeypatch)
    _forget_oldpkg()


def _run_case(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    old_src: str,
    new_src: str,
    qualname: str = "f",
    callable_kind: str = "function",
    args_repr: tuple[str, ...] = (),
    field: str = "value",
    old: Observation | None = None,
    new: Observation | None = None,
) -> None:
    result = make_divergence_result(
        f"oldpkg/mod.py::{qualname}",
        path="oldpkg/mod.py",
        qualname=qualname,
        callable_kind=callable_kind,
        args_repr=args_repr,
        field=field,
        old=old,
        new=new,
    )
    _assert_snippet_switches(tmp_path, monkeypatch, pytest_snippet(result), old_src, new_src)


def test_generated_snippets_pass_on_old_and_fail_on_new(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_case(
        tmp_path,
        monkeypatch,
        old_src="def f(text):\n    return text.upper()\n",
        new_src="def f(text):\n    return text.lower()\n",
        args_repr=("'ab'",),
        old=obs_return("'AB'"),
        new=obs_return("'ab'"),
    )
    _run_case(
        tmp_path,
        monkeypatch,
        old_src="def f():\n    return 1\n",
        new_src="def f():\n    return 1.0\n",
        old=obs_return("1"),
        new=obs_return("1.0"),
    )
    _run_case(
        tmp_path,
        monkeypatch,
        old_src="def f():\n    return 0.0\n",
        new_src="def f():\n    return -0.0\n",
        old=obs_return("0.0"),
        new=obs_return("-0.0"),
    )
    _run_case(
        tmp_path,
        monkeypatch,
        old_src="def f():\n    return float('nan')\n",
        new_src="def f():\n    return 0.0\n",
        old=obs_return("nan"),
        new=obs_return("0.0"),
    )
    _run_case(
        tmp_path,
        monkeypatch,
        old_src="def f(text):\n    raise ValueError('old message')\n",
        new_src="def f(text):\n    raise ValueError('new message')\n",
        args_repr=("'ab'",),
        field="message",
        old=obs_raise("builtins.ValueError", "old message"),
        new=obs_raise("builtins.ValueError", "new message"),
    )
    _run_case(
        tmp_path,
        monkeypatch,
        old_src="def f(items):\n    items.append(1)\n    return items\n",
        new_src="def f(items):\n    items.append(2)\n    return items\n",
        args_repr=("[]",),
        field="mutation",
        old=obs_return("[]", mutated_repr="(([1],), {})"),
        new=obs_return("[]", mutated_repr="(([2],), {})"),
    )


# ------------------------------------------------------------- Markdown safety


def test_markdown_inline_code_outgrows_backticks_and_collapses_newlines() -> None:
    result = make_divergence_result(
        "textkit/ticks.py::slugify",
        old=obs_return("'a`b'"),
        new=obs_return("'c'"),
    )
    md = to_markdown(make_receipt([result]))
    assert "Old: returns ``'a`b'``" in md

    multiline = make_divergence_result(
        "textkit/ticks.py::slugify",
        old=obs_return("'line1\nline2'"),
        new=obs_return("'c'"),
    )
    multiline_md = to_markdown(make_receipt([multiline]))
    assert "Old: returns `'line1 line2'`" in multiline_md
    assert "line1\nline2" not in multiline_md

    padded = make_divergence_result(
        "textkit/ticks.py::slugify",
        old=obs_return("`x`"),
        new=obs_return("'c'"),
    )
    padded_md = to_markdown(make_receipt([padded]))
    assert "Old: returns `` `x` ``" in padded_md


def test_markdown_fence_outgrows_backticks_in_the_snippet() -> None:
    result = make_divergence_result(
        "textkit/ticks.py::slugify",
        old=obs_return(repr("```")),
        new=obs_return(repr("````")),
    )
    md = to_markdown(make_receipt([result]))
    assert "````python\n" in md
    assert "\n````\n" in md
    match = re.search(r"````python\n(.*?)\n````", md, re.S)
    assert match is not None
    compile(match.group(1), "<snippet>", "exec")


def test_markdown_table_cells_escape_pipes_and_collapse_newlines() -> None:
    result = make_no_div_result("pkg/mod.py::a|b\nc")
    md = to_markdown(make_receipt([result]))
    assert "| `pkg/mod.py::a\\|b c` |" in md
    assert "|b\nc" not in md
    row = next(line for line in md.splitlines() if line.startswith("| `pkg/"))
    assert row.count("\\|") == 1
    assert row.count("|") == 6


def test_markdown_escapes_html_in_free_text() -> None:
    detail = "<script>alert('x')</script> & more"
    unver = make_unver_result("pkg/x.py::f", Reason.NO_STRATEGY, detail=detail)
    strategy = Strategy(source="override", expr="x=st.integers()", model="<b>m</b>", rounds=1)
    div = make_divergence_result(
        "textkit/slug.py::slugify",
        strategy=strategy,
        old=obs_return("'a-b'"),
        new=obs_return("'a--b'"),
    )
    md = to_markdown(make_receipt([unver, div]))
    assert "<script>" not in md
    assert "&lt;script&gt;alert('x')&lt;/script&gt; &amp; more" in md
    assert "<b>" not in md
    assert "&lt;b&gt;m&lt;/b&gt;" in md


def test_markdown_preserves_unicode_target_text() -> None:
    result = make_divergence_result(
        "pkg/mö.py::fünc",
        path="pkg/mö.py",
        qualname="fünc",
        args_repr=("'héllo'",),
        old=obs_return("'héllo wörld'"),
        new=obs_return("'hello world'"),
    )
    md = to_markdown(make_receipt([result]))
    assert "| `pkg/mö.py::fünc` |" in md
    assert "<code>fünc</code>" in md
    assert "Input: `fünc('héllo')`" in md
    assert "Old: returns `'héllo wörld'`" in md


def test_markdown_blank_line_after_every_summary() -> None:
    md = to_markdown(
        make_receipt(
            [
                make_divergence_result(),
                make_no_div_result(),
                make_unver_result("textkit/io.py::load_words", Reason.IO_STATIC),
                make_skipped_result(),
            ]
        )
    )
    lines = md.splitlines()
    summaries = [i for i, line in enumerate(lines) if line.startswith("<details") and "<summary>" in line]
    assert len(summaries) == 4
    for index in summaries:
        assert lines[index + 1] == "", lines[index]


def test_markdown_marks_unshrunk_divergences() -> None:
    shrunk = make_divergence_result("textkit/slug.py::slugify", shrunk=True)
    shrunk_md = to_markdown(make_receipt([shrunk]))
    assert "unshrunk" not in shrunk_md

    unshrunk = make_divergence_result("textkit/slug.py::slugify", shrunk=False)
    unshrunk_md = to_markdown(make_receipt([unshrunk]))
    assert unshrunk_md.count("unshrunk") == 1
    block_start = unshrunk_md.index("<details open>")
    block = unshrunk_md[block_start : unshrunk_md.index("</details>", block_start)]
    assert "unshrunk" in block
    assert "Field: `value`" in block


def test_markdown_new_and_deleted_labels_sort_last_by_id() -> None:
    new_result = FunctionResult(pair=make_pair("pkg/aaa.py::added", status="new"), verdict=None, elapsed_s=0.0)
    deleted = FunctionResult(pair=make_pair("pkg/zzz.py::gone", status="deleted"), verdict=None, elapsed_s=0.0)
    no_div = make_no_div_result("pkg/zzz.py::fill")
    md = to_markdown(make_receipt([new_result, deleted, no_div]))
    rows = [line for line in md.splitlines() if line.startswith("| `")]
    ids = [re.match(r"\| `([^`]+)`", line).group(1) for line in rows]  # type: ignore[union-attr]
    assert ids == ["pkg/zzz.py::fill", "pkg/aaa.py::added", "pkg/zzz.py::gone"]
    assert "| `pkg/aaa.py::added` | ➖ NEW |  |  |" in md
    assert "| `pkg/zzz.py::gone` | ➖ DELETED |  |  |" in md
    assert "<summary>➖ <code>added</code>: new</summary>" in md
    assert "<summary>➖ <code>gone</code>: deleted</summary>" in md
    assert "SKIPPED" not in md


# ---------------------------------------------------------------- determinism


def test_markdown_and_json_do_not_depend_on_input_order() -> None:
    encoded = encode((("A  b", 2), {"count": 3, "sep": "-"}))
    kwargs_a = {"sep": "'-'", "count": "3"}
    kwargs_b = {"count": "3", "sep": "'-'"}
    first = make_divergence_result(
        "textkit/slug.py::slugify",
        args_repr=("'A  b'", "2"),
        kwargs_repr=kwargs_a,
        args_encoded=encoded,
        old=obs_return("'a-b'"),
        new=obs_return("'a--b'"),
    )
    second = make_divergence_result(
        "textkit/slug.py::slugify",
        args_repr=("'A  b'", "2"),
        kwargs_repr=kwargs_b,
        args_encoded=encoded,
        old=obs_return("'a-b'"),
        new=obs_return("'a--b'"),
    )
    others = [
        make_no_div_result("textkit/wrap.py::fill"),
        make_unver_result("textkit/io.py::load_words", Reason.IO_STATIC),
        make_skipped_result(),
    ]
    forward = make_receipt([first, *others])
    backward = make_receipt([*reversed(others), second])
    assert to_markdown(forward) == to_markdown(backward)
    assert to_json(forward) == to_json(backward)
    md = to_markdown(forward)
    assert "Input: `slugify('A  b', 2, count=3, sep='-')`" in md


# ------------------------------------------------------------------ body budget


def test_markdown_drops_rows_and_reports_the_remainder() -> None:
    long_id = "pkg/" + "d" * 400 + ".py::fn"
    results = [make_no_div_result(f"{long_id}_{i:03d}") for i in range(200)]
    md = to_markdown(make_receipt(results))
    assert len(md) < 60_000
    assert "more rows; see receipt.json" in md
    assert md.count(DISCLAIMER) == 1
    assert md.endswith("Seed 1729 · seam 0.1.0\n")
    rows = [line for line in md.splitlines() if line.startswith("| `pkg/")]
    assert 0 < len(rows) < 200


def test_markdown_final_cap_stays_strictly_under_the_limit() -> None:
    huge = "pkg/" + "h" * 70_000 + ".py::fn"
    result = make_no_div_result(huge)
    md = to_markdown(make_receipt([result]))
    assert len(md) < 60_000
    assert len(md) > 59_000
    assert md.count(DISCLAIMER) == 1
    assert md.endswith("Seed 1729 · seam 0.1.0\n")
    assert "h" * 70_000 not in md


# ---------------------------------------------------------------------- wording


def test_banned_wording_absent_from_markdown_json_and_source() -> None:
    banned = tuple(
        "".join(parts)
        for parts in (
            ("equi", "valent"),
            ("pro", "ven"),
            ("veri", "fied"),
            ("guaran", "teed"),
        )
    )
    receipt = full_receipt()
    receipt = make_receipt(
        list(receipt.results)
        + [
            make_divergence_result(
                "textkit/exc.py::check",
                old=obs_raise("builtins.ValueError", "bad"),
                new=obs_return("None"),
                field="kind",
            ),
            make_divergence_result(
                "textkit/mut.py::append_item",
                old=obs_return("'a-b'", mutated_repr="(['x'], {})"),
                new=obs_return("'a-b'", mutated_repr="(['y'], {})"),
                field="mutation",
            ),
        ]
    )
    md = to_markdown(receipt)
    assert md.count(DISCLAIMER) == 1
    md_without_disclaimer = "\n".join(line for line in md.splitlines() if line != DISCLAIMER)
    assert DISCLAIMER not in md_without_disclaimer

    source = (REPO_ROOT / "seam_diff" / "receipt.py").read_text(encoding="utf-8")
    texts = {
        "markdown": md_without_disclaimer,
        "json": to_json(receipt),
        "source": source,
    }
    for name, text in texts.items():
        lowered = text.lower()
        for word in banned:
            assert word not in lowered, f"banned word found in {name}"


def test_reason_text_used_for_all_unverifiable_codes() -> None:
    results = []
    for i, reason in enumerate(Reason):
        results.append(make_unver_result(f"pkg/m_{i:02d}.py::fn_{i:02d}", reason, detail=f"detail {reason.value}"))
    receipt = make_receipt(results)
    md = to_markdown(receipt)
    data = to_dict(receipt)
    for i, reason in enumerate(Reason):
        assert f"⚪ UNVERIFIABLE: {REASON_TEXT[reason]}" in md
        entry = next(r for r in data["results"] if r["id"] == f"pkg/m_{i:02d}.py::fn_{i:02d}")
        assert entry["verdict"] == "UNVERIFIABLE"
        assert entry["reason"] == reason.value
        assert entry["detail"] == f"detail {reason.value}"


# -------------------------------------------------------------- strict validation


def _expect_invalid(data: Any) -> None:
    with pytest.raises(ReceiptValidationError):
        validate_receipt_dict(data)


def _result_index(data: dict[str, Any], *, verdict: str | None = None, status: str | None = None) -> int:
    for index, result in enumerate(data["results"]):
        if verdict is not None and result["verdict"] == verdict:
            return index
        if status is not None and result["status"] == status:
            return index
    raise AssertionError("no matching result")


def test_validate_receipt_dict_accepts_contract_shape_and_roundtrips() -> None:
    receipt = full_receipt()
    data = to_dict(receipt)
    assert validate_receipt_dict(data) == data
    text = to_json(receipt)
    assert validate_receipt_json(text) == data
    rebuilt = receipt_from_dict(data)
    assert to_markdown(rebuilt) == to_markdown(receipt)
    assert to_markdown(receipt_from_dict(validate_receipt_json(text))) == to_markdown(receipt)
    assert to_json(rebuilt) == text
    assert MARKER == "<!-- seam:v1 -->"


def test_receipt_from_dict_roundtrips_staticmethod_and_needs_receiver() -> None:
    results = list(full_receipt().results) + [
        make_divergence_result("textkit/m.py::Cls.m", qualname="Cls.m", callable_kind="staticmethod"),
        make_unver_result("textkit/m.py::Box.get", Reason.NEEDS_RECEIVER),
    ]
    receipt = make_receipt(results)
    data = to_dict(receipt)
    rebuilt = receipt_from_dict(validate_receipt_dict(data))
    assert to_markdown(rebuilt) == to_markdown(receipt)
    by_id = {r.pair.id: r for r in rebuilt.results}
    assert by_id["textkit/m.py::Cls.m"].pair.callable_kind == "staticmethod"
    assert by_id["textkit/m.py::Box.get"].pair.callable_kind == "method"
    assert by_id["textkit/slug.py::slugify"].pair.callable_kind == "function"


def test_validate_receipt_json_rejects_oversized_and_malformed() -> None:
    receipt = full_receipt()
    text = to_json(receipt)
    size = len(text.encode("utf-8"))
    assert validate_receipt_json(text, max_bytes=size) == to_dict(receipt)
    with pytest.raises(ReceiptValidationError):
        validate_receipt_json(text, max_bytes=size - 1)
    for bad in ("", "not json", "[]", "null", '"x"', "{", '{"a": 1}', "{}"):
        with pytest.raises(ReceiptValidationError):
            validate_receipt_json(bad)
    with pytest.raises(ReceiptValidationError):
        validate_receipt_json(text, max_bytes=-1)
    with pytest.raises(ReceiptValidationError):
        validate_receipt_json(text, max_bytes=True)
    with pytest.raises(ReceiptValidationError):
        validate_receipt_json(b"{}")  # type: ignore[arg-type]
    with pytest.raises(ReceiptValidationError):
        validate_receipt_json(text.encode("utf-8"))  # type: ignore[arg-type]


def test_validate_receipt_json_rejects_nan_and_infinity_constants() -> None:
    data = to_dict(full_receipt())
    base = json.dumps(data, sort_keys=True)
    nan_text = base.replace('"elapsed_s": 41.04', '"elapsed_s": NaN')
    assert nan_text != base
    with pytest.raises(ReceiptValidationError, match="NaN"):
        validate_receipt_json(nan_text)
    for token in ("Infinity", "-Infinity"):
        text = base.replace('"elapsed_s": 41.04', f'"elapsed_s": {token}')
        assert text != base
        with pytest.raises(ReceiptValidationError):
            validate_receipt_json(text)
    bad = copy.deepcopy(data)
    bad["elapsed_s"] = float("nan")
    _expect_invalid(bad)
    bad = copy.deepcopy(data)
    bad["results"][0]["elapsed_s"] = float("inf")
    _expect_invalid(bad)


def test_validate_receipt_dict_rejects_unknown_missing_and_wrong_schema() -> None:
    data = to_dict(full_receipt())
    bad = copy.deepcopy(data)
    bad["extra"] = 1
    _expect_invalid(bad)
    bad = copy.deepcopy(data)
    del bad["repo"]
    _expect_invalid(bad)
    for schema in ("seam/v2", "", None, 1):
        bad = copy.deepcopy(data)
        bad["schema"] = schema
        _expect_invalid(bad)
    for value in ([], None, "x", 1, True, ()):
        _expect_invalid(value)


def test_validate_receipt_dict_rejects_bad_top_level_fields() -> None:
    base = to_dict(full_receipt())
    cases = [
        ("tool_version", ""),
        ("tool_version", "x" * 65),
        ("tool_version", 1),
        ("tool_version", None),
        ("repo", ""),
        ("repo", "x" * 201),
        ("repo", 7),
        ("base_sha", "abc123"),
        ("base_sha", "abc123g"),
        ("base_sha", "a" * 65),
        ("base_sha", 123),
        ("head_sha", "xyz12345"),
        ("head_sha", None),
        ("seed", True),
        ("seed", False),
        ("seed", 1.0),
        ("seed", "1729"),
        ("started_at", "x" * 65),
        ("started_at", 123),
        ("started_at", None),
        ("elapsed_s", -0.1),
        ("elapsed_s", float("nan")),
        ("elapsed_s", float("inf")),
        ("elapsed_s", True),
        ("elapsed_s", "1"),
    ]
    for key, value in cases:
        bad = copy.deepcopy(base)
        bad[key] = value
        with pytest.raises(ReceiptValidationError):
            validate_receipt_dict(bad)
    ok = copy.deepcopy(base)
    ok["base_sha"] = "abc1234"
    ok["head_sha"] = "A" * 64
    ok["tool_version"] = "v" * 64
    ok["repo"] = "r" * 200
    ok["started_at"] = "s" * 64
    assert validate_receipt_dict(ok) == ok


def test_validate_receipt_dict_rejects_bad_config() -> None:
    base = to_dict(full_receipt())
    cases = [
        lambda c: c.pop("max_examples"),
        lambda c: c.update({"extra": 1}),
        lambda c: c.update({"max_examples": True}),
        lambda c: c.update({"max_examples": -1}),
        lambda c: c.update({"max_examples": 1.5}),
        lambda c: c.update({"time_budget_s": -1}),
        lambda c: c.update({"time_budget_s": float("inf")}),
        lambda c: c.update({"time_budget_s": True}),
        lambda c: c.update({"timeout_s": -1}),
        lambda c: c.update({"timeout_s": "2"}),
        lambda c: c.update({"float_tol": -0.1}),
        lambda c: c.update({"float_tol": float("nan")}),
        lambda c: c.update({"float_tol": "0.1"}),
        lambda c: c.update({"compare_messages": 1}),
        lambda c: c.update({"compare_messages": None}),
    ]
    for mutate in cases:
        bad = copy.deepcopy(base)
        mutate(bad["config"])
        with pytest.raises(ReceiptValidationError):
            validate_receipt_dict(bad)
    bad = copy.deepcopy(base)
    bad["config"] = []
    _expect_invalid(bad)
    ok = copy.deepcopy(base)
    ok["config"]["float_tol"] = 0.001
    ok["config"]["time_budget_s"] = 0
    assert validate_receipt_dict(ok) == ok


def test_validate_receipt_dict_rejects_spoofed_totals() -> None:
    base = to_dict(full_receipt())
    assert base["totals"] == {
        "divergence": 1,
        "no_divergence_found": 1,
        "unverifiable": 3,
        "skipped": 1,
    }
    for key in ("divergence", "no_divergence_found", "unverifiable", "skipped"):
        for value in (base["totals"][key] + 1, base["totals"][key] - 1, -1, True, 1.0, "1", None):
            bad = copy.deepcopy(base)
            bad["totals"][key] = value
            with pytest.raises(ReceiptValidationError):
                validate_receipt_dict(bad)
        bad = copy.deepcopy(base)
        del bad["totals"][key]
        _expect_invalid(bad)
    bad = copy.deepcopy(base)
    bad["totals"]["extra"] = 0
    _expect_invalid(bad)
    bad = copy.deepcopy(base)
    bad["totals"] = []
    _expect_invalid(bad)
    bad = copy.deepcopy(base)
    bad["results"].append(copy.deepcopy(bad["results"][0]))
    _expect_invalid(bad)


def test_validate_receipt_dict_rejects_bad_results_structure_and_limit() -> None:
    base = to_dict(full_receipt())
    bad = copy.deepcopy(base)
    bad["results"] = {}
    _expect_invalid(bad)
    bad = copy.deepcopy(base)
    bad["results"].append("not a dict")
    _expect_invalid(bad)

    template = to_dict(make_receipt([make_no_div_result("pkg/m_000.py::f_000")]))["results"][0]
    too_many = copy.deepcopy(base)
    too_many["results"] = [copy.deepcopy(template) for _ in range(501)]
    too_many["totals"] = {"divergence": 0, "no_divergence_found": 501, "unverifiable": 0, "skipped": 0}
    with pytest.raises(ReceiptValidationError, match="500"):
        validate_receipt_dict(too_many)
    too_many["results"] = too_many["results"][:500]
    too_many["totals"]["no_divergence_found"] = 500
    assert validate_receipt_dict(too_many)["totals"]["no_divergence_found"] == 500


def test_validate_receipt_dict_rejects_bad_result_fields() -> None:
    base = to_dict(full_receipt())
    div_index = _result_index(base, verdict="DIVERGENCE")

    def expect_invalid(mutate: Any) -> None:
        bad = copy.deepcopy(base)
        mutate(bad["results"][div_index])
        with pytest.raises(ReceiptValidationError):
            validate_receipt_dict(bad)

    expect_invalid(lambda r: r.update({"extra": 1}))
    expect_invalid(lambda r: r.pop("path"))
    for key, value in (
        ("id", ""),
        ("id", 1),
        ("path", ""),
        ("path", None),
        ("old_path", ""),
        ("old_path", 1),
        ("qualname", ""),
        ("qualname", 1),
        ("status", "bogus"),
        ("status", None),
        ("verdict", "MAYBE"),
        ("reason", "bogus"),
        ("detail", 123),
        ("inputs_run", True),
        ("inputs_run", -1),
        ("inputs_run", 1.0),
        ("inputs_run", "1"),
        ("inputs_rejected", True),
        ("inconclusive", -1),
        ("repro", 123),
        ("elapsed_s", -1),
        ("elapsed_s", float("nan")),
        ("elapsed_s", True),
        ("queued_via", ""),
        ("queued_via", 1),
        ("purity_flags", {}),
    ):
        expect_invalid(lambda r, k=key, v=value: r.update({k: v}))
    expect_invalid(lambda r: r["purity_flags"].append("x"))
    expect_invalid(lambda r: r["purity_flags"].append({"code": "io_static"}))
    expect_invalid(
        lambda r: r["purity_flags"].append({"code": "io_static", "side": "both", "line": 1, "detail": "x"})
    )
    expect_invalid(
        lambda r: r["purity_flags"].append({"code": "io_observed", "side": "old", "line": 1, "detail": "x"})
    )
    expect_invalid(
        lambda r: r["purity_flags"].append({"code": "io_static", "side": "old", "line": True, "detail": "x"})
    )
    expect_invalid(
        lambda r: r["purity_flags"].append({"code": "io_static", "side": "old", "line": 0, "detail": "x"})
    )
    expect_invalid(
        lambda r: r["purity_flags"].append({"code": "io_static", "side": "old", "line": 1, "detail": 2})
    )
    expect_invalid(
        lambda r: r["purity_flags"].append(
            {"code": "io_static", "side": "old", "line": 1, "detail": "x", "extra": 1}
        )
    )


def test_validate_receipt_dict_rejects_bad_verdict_status_reason_combinations() -> None:
    base = to_dict(full_receipt())
    div_index = _result_index(base, verdict="DIVERGENCE")
    no_div_index = _result_index(base, verdict="NO_DIVERGENCE_FOUND")
    unver_index = _result_index(base, verdict="UNVERIFIABLE")
    skipped_index = _result_index(base, status="skipped")

    bad = copy.deepcopy(base)
    bad["results"][skipped_index]["verdict"] = "DIVERGENCE"
    _expect_invalid(bad)

    for status in ("new", "deleted"):
        bad = copy.deepcopy(base)
        item = copy.deepcopy(bad["results"][skipped_index])
        item["id"] = f"pkg/{status}.py::x"
        item["status"] = status
        item["verdict"] = "DIVERGENCE"
        bad["results"].append(item)
        _expect_invalid(bad)

    bad = copy.deepcopy(base)
    bad["results"][div_index]["verdict"] = None
    bad["results"][div_index]["divergence"] = None
    bad["totals"]["divergence"] = 0
    _expect_invalid(bad)

    bad = copy.deepcopy(base)
    bad["results"][unver_index]["reason"] = None
    _expect_invalid(bad)

    for index in (no_div_index, div_index):
        bad = copy.deepcopy(base)
        bad["results"][index]["reason"] = "io_static"
        _expect_invalid(bad)

    for index in (no_div_index, unver_index):
        bad = copy.deepcopy(base)
        bad["results"][index]["divergence"] = copy.deepcopy(bad["results"][div_index]["divergence"])
        _expect_invalid(bad)

    bad = copy.deepcopy(base)
    bad["results"][skipped_index]["reason"] = "no_strategy"
    _expect_invalid(bad)


def test_validate_receipt_dict_rejects_bad_coverage_strategy_divergence_and_encoded() -> None:
    base = to_dict(full_receipt())
    div_index = _result_index(base, verdict="DIVERGENCE")

    def expect_invalid(mutate: Any) -> None:
        bad = copy.deepcopy(base)
        mutate(bad["results"][div_index])
        with pytest.raises(ReceiptValidationError):
            validate_receipt_dict(bad)

    for key in ("old_branch_pct", "new_branch_pct", "tests_branch_pct"):
        expect_invalid(lambda r, k=key: r["coverage"].update({k: 101}))
        expect_invalid(lambda r, k=key: r["coverage"].update({k: -1}))
        expect_invalid(lambda r, k=key: r["coverage"].update({k: True}))
        expect_invalid(lambda r, k=key: r["coverage"].update({k: float("nan")}))
        expect_invalid(lambda r, k=key: r["coverage"].update({k: "50"}))
    expect_invalid(lambda r: r["coverage"].pop("old_unreached"))
    expect_invalid(lambda r: r["coverage"].update({"old_unreached": {}}))
    expect_invalid(lambda r: r["coverage"]["old_unreached"].append({"line": True, "cond": "x"}))
    expect_invalid(lambda r: r["coverage"]["old_unreached"].append({"line": 0, "cond": "x"}))
    expect_invalid(lambda r: r["coverage"]["old_unreached"].append({"line": 1, "cond": 2}))
    expect_invalid(lambda r: r["coverage"]["old_unreached"].append({"line": 1, "cond": "x", "extra": 1}))
    expect_invalid(lambda r: r.update({"coverage": []}))

    for key, value in (
        ("source", "unknown"),
        ("source", None),
        ("expr", 1),
        ("model", 1),
        ("rounds", True),
        ("rounds", -1),
        ("rejection_rate", 1.5),
        ("rejection_rate", -0.1),
        ("rejection_rate", True),
        ("cache_key", 1),
    ):
        expect_invalid(lambda r, k=key, v=value: r["strategy"].update({k: v}))
    expect_invalid(lambda r: r["strategy"].pop("expr"))
    expect_invalid(lambda r: r["strategy"].update({"extra": 1}))
    expect_invalid(lambda r: r.update({"strategy": []}))

    expect_invalid(lambda r: r["divergence"].pop("old"))
    expect_invalid(lambda r: r["divergence"].update({"extra": 1}))
    expect_invalid(lambda r: r["divergence"].update({"field": "bogus"}))
    expect_invalid(lambda r: r["divergence"].update({"args_repr": "x"}))
    expect_invalid(lambda r: r["divergence"].update({"args_repr": [1]}))
    expect_invalid(lambda r: r["divergence"].update({"kwargs_repr": []}))
    expect_invalid(lambda r: r["divergence"].update({"kwargs_repr": {"sep": 1}}))
    expect_invalid(lambda r: r["divergence"].update({"shrunk": 1}))
    expect_invalid(lambda r: r["divergence"]["old"].update({"kind": "bogus"}))
    expect_invalid(lambda r: r["divergence"]["old"].update({"extra": 1}))
    expect_invalid(lambda r: r["divergence"]["old"].update({"value_repr": 1}))
    expect_invalid(lambda r: r["divergence"]["new"].update({"kind": "bogus"}))
    expect_invalid(lambda r: r.update({"divergence": []}))

    expect_invalid(lambda r: r["divergence"].update({"args_encoded": {1: "x"}}))
    expect_invalid(lambda r: r["divergence"].update({"args_encoded": (1, 2)}))
    expect_invalid(lambda r: r["divergence"].update({"args_encoded": {1, 2}}))
    expect_invalid(lambda r: r["divergence"].update({"args_encoded": b"x"}))
    expect_invalid(lambda r: r["divergence"].update({"args_encoded": float("nan")}))
    expect_invalid(lambda r: r["divergence"].update({"args_encoded": object()}))
    nested: Any = 1
    for _ in range(40):
        nested = [nested]
    expect_invalid(lambda r: r["divergence"].update({"args_encoded": nested}))


def test_validate_receipt_json_rejects_deep_nesting_without_recursion_error() -> None:
    deep = "[" * 5000 + "]" * 5000
    with pytest.raises(ReceiptValidationError):
        validate_receipt_json(deep)
    deep_dict = '{"a": ' * 5000 + "1" + "}" * 5000
    with pytest.raises(ReceiptValidationError):
        validate_receipt_json(deep_dict)
    data = to_dict(make_receipt([make_divergence_result()]))
    nested: Any = 1
    for _ in range(100):
        nested = [nested]
    data["results"][0]["divergence"]["args_encoded"] = nested
    with pytest.raises(ReceiptValidationError):
        validate_receipt_dict(data)
    text = json.dumps(data)
    with pytest.raises(ReceiptValidationError):
        validate_receipt_json(text)


def test_validate_receipt_dict_bounds_ints_and_string_lengths() -> None:
    base = to_dict(full_receipt())
    div_index = _result_index(base, verdict="DIVERGENCE")

    bad = copy.deepcopy(base)
    bad["seed"] = 10**5000
    with pytest.raises(ReceiptValidationError):
        validate_receipt_dict(bad)
    bad = copy.deepcopy(base)
    bad["seed"] = 2**128
    with pytest.raises(ReceiptValidationError):
        validate_receipt_dict(bad)
    ok = copy.deepcopy(base)
    ok["seed"] = -(2**127)
    assert validate_receipt_dict(ok) == ok

    def expect_invalid(mutate: Any) -> None:
        bad = copy.deepcopy(base)
        mutate(bad)
        with pytest.raises(ReceiptValidationError):
            validate_receipt_dict(bad)

    def expect_result_invalid(mutate: Any) -> None:
        def apply(data: dict[str, Any]) -> None:
            mutate(data["results"][div_index])

        expect_invalid(apply)

    expect_invalid(lambda d: d["config"].update({"max_examples": 10**5000}))
    for key in ("divergence", "no_divergence_found", "unverifiable", "skipped"):
        expect_invalid(lambda d, k=key: d["totals"].update({k: 10**5000}))

    for key in ("id", "path", "old_path", "qualname"):
        expect_result_invalid(lambda r, k=key: r.update({k: "x" * 513}))
    for key in ("detail", "repro", "queued_via"):
        expect_result_invalid(lambda r, k=key: r.update({k: "x" * 4097}))
    for key in ("expr", "model", "cache_key"):
        expect_result_invalid(lambda r, k=key: r["strategy"].update({k: "x" * 4097}))
    expect_result_invalid(lambda r: r["coverage"]["old_unreached"][0].update({"cond": "x" * 4097}))
    expect_result_invalid(lambda r: r["purity_flags"][0].update({"detail": "x" * 4097}))
    expect_result_invalid(lambda r: r["divergence"].update({"args_repr": ["x" * 4097]}))
    expect_result_invalid(lambda r: r["divergence"].update({"kwargs_repr": {"k": "x" * 4097}}))
    expect_result_invalid(lambda r: r["divergence"].update({"kwargs_repr": {"x" * 4097: "1"}}))
    expect_result_invalid(lambda r: r["divergence"]["old"].update({"value_repr": "x" * 4097}))
    expect_result_invalid(lambda r: r["divergence"]["old"].update({"exc_type": "x" * 4097}))
    expect_result_invalid(lambda r: r["divergence"]["old"].update({"exc_msg": "x" * 4097}))
    expect_result_invalid(lambda r: r["divergence"]["old"].update({"mutated_repr": "x" * 4097}))
    expect_result_invalid(lambda r: r["divergence"]["old"].update({"io_event": "x" * 4097}))

    for key in ("inputs_run", "inputs_rejected", "inconclusive"):
        expect_result_invalid(lambda r, k=key: r.update({k: 10**5000}))
    expect_result_invalid(lambda r: r["strategy"].update({"rounds": 10**5000}))
    expect_result_invalid(lambda r: r["coverage"]["old_unreached"][0].update({"line": 10**5000}))
    expect_result_invalid(lambda r: r["purity_flags"][0].update({"line": 10**5000}))


# --------------------------------------------------------- markdown injection


def test_markdown_neutralizes_links_images_and_autolinks() -> None:
    strategy = Strategy(
        source="model",
        expr="s=st.integers()",
        model="[phish](https://evil.example)",
        rounds=1,
    )
    div = make_divergence_result(
        "textkit/slug.py::slugify",
        qualname="[phish](https://evil.example)",
        strategy=strategy,
        old=obs_return("'a'"),
        new=obs_return("'b'"),
    )
    detail = (
        "![track](https://evil.example/pixel.png) [click](https://evil.example) "
        "https://evil.example www.evil.example a@evil.example"
    )
    unver = make_unver_result("textkit/io.py::load_words", Reason.IO_STATIC, detail=detail)
    md = to_markdown(make_receipt([div, unver]))
    outside = re.sub(r"`{3,}python\n.*?\n`{3,}", "", md, flags=re.S)
    outside = re.sub(r"`+[^`]*`+", "", outside)
    assert "](https://evil.example" not in outside
    assert "![track]" not in outside
    assert "https://evil.example" not in outside
    assert "www.evil.example" not in outside
    assert "@evil.example" not in outside
    assert "Strategy: `s=st.integers()` (&#91;phish&#93;(https&#58;//evil.example), 1 round)" in md
    assert "Detail: !&#91;track&#93;(https&#58;//evil.example/pixel.png)" in md


def test_markdown_escapes_adversarial_text_and_rejects_bad_artifact_urls() -> None:
    result = make_divergence_result(
        "pkg/x.py::f",
        path="pkg/x.py",
        qualname="<script>alert(1)</script>",
        old=obs_return("'<img src=x onerror=alert(1)>'"),
        new=obs_return("'<b>new</b>'"),
    )
    unver = make_unver_result("pkg/x.py::g", Reason.NO_STRATEGY, detail="<script>alert('x')</script>")
    md = to_markdown(make_receipt([result, unver]))
    assert "<code>&lt;script&gt;alert(1)&lt;/script&gt;</code>" in md
    assert "&lt;script&gt;alert('x')&lt;/script&gt;" in md
    assert "`'<img src=x onerror=alert(1)>'`" in md
    assert "`'<b>new</b>'`" in md
    assert "| `pkg/x.py::f` |" in md
    without_code = re.sub(r"`{3,}python\n.*?\n`{3,}", "", md, flags=re.S)
    without_code = re.sub(r"`+[^`]*`+", "", without_code)
    for tag in ("<script>", "<img", "<b>"):
        assert tag not in without_code


def test_markdown_artifact_url_footer_and_validation() -> None:
    receipt = make_receipt([make_divergence_result()])
    url = "https://github.com/owner/name/actions/runs/1/artifacts/2?x=1&y=2"
    md = to_markdown(receipt, artifact_url=url)
    assert md.endswith(f"Seed 1729 · seam 0.1.0 · [receipt.json]({url})\n")
    assert md.count(DISCLAIMER) == 1
    assert md.startswith(MARKER + "\n")

    invalid: list[Any] = [
        "http://example.com/receipt.json",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "https://example.com/a b",
        "https://example.com/a\nb",
        "https://example.com/a\tb",
        "https://example.com/a\rb",
        "https://example.com/a\x00b",
        "https://example.com/a\x7fb",
        "https://example.com/<x>",
        "https://example.com/(x)",
        "https://example.com/[x]",
        'https://example.com/"x"',
        "https://example.com/'x'",
        "https://example.com/`x`",
        "https://" + "a" * 2048,
        123,
        b"https://example.com/x",
    ]
    for bad in invalid:
        with pytest.raises(ValueError):
            to_markdown(receipt, artifact_url=bad)  # type: ignore[arg-type]

    longest = "https://" + "a" * 2040
    assert len(longest) == 2048
    assert f"[receipt.json]({longest})" in to_markdown(receipt, artifact_url=longest)

    huge = "pkg/" + "h" * 70_000 + ".py::fn"
    capped = to_markdown(make_receipt([make_no_div_result(huge)]), artifact_url=url)
    assert len(capped) < 60_000
    assert capped.endswith(f"Seed 1729 · seam 0.1.0 · [receipt.json]({url})\n")


# --------------------------------------------------------- staticmethod snippet


def test_pytest_snippet_staticmethod_variants_and_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for qualname in ("Cls", "A.B.m", "2Cls.m", "Cls.class", "Cls.m-n", "Cls.", ".m", "Cls.m.n"):
        result = make_divergence_result(
            f"textkit/m.py::{qualname}", qualname=qualname, callable_kind="staticmethod"
        )
        assert pytest_snippet(result) is None, qualname

    raising = make_divergence_result(
        "textkit/m.py::Cls.m",
        qualname="Cls.m",
        callable_kind="staticmethod",
        old=obs_raise("pkg.Cls", "boom"),
        new=obs_return("None"),
        field="kind",
    )
    assert pytest_snippet(raising) is None

    custom = make_divergence_result(
        "textkit/m.py::Cls.m",
        qualname="Cls.m",
        callable_kind="staticmethod",
        old=obs_raise("builtins.ValueError", "bad"),
        new=obs_return("None"),
        field="kind",
    )
    snippet = pytest_snippet(custom)
    assert snippet is not None
    assert "from textkit.m import Cls" in snippet
    assert "with pytest.raises(ValueError) as exc_info:" in snippet
    assert "        Cls.m('A  b')" in snippet
    compile(snippet, "<snippet>", "exec")

    _run_case(
        tmp_path,
        monkeypatch,
        old_src=(
            "class Box:\n"
            "    @staticmethod\n"
            "    def f(text):\n"
            "        return text.upper()\n"
        ),
        new_src=(
            "class Box:\n"
            "    @staticmethod\n"
            "    def f(text):\n"
            "        return text.lower()\n"
        ),
        qualname="Box.f",
        callable_kind="staticmethod",
        args_repr=("'ab'",),
        old=obs_return("'AB'"),
        new=obs_return("'ab'"),
    )



# ------------------------------------------------------- resource profiles (seam/v1)


def _make_profile(
    *,
    param: str = "items",
    scaling: bool = True,
    mem_regression: bool = False,
    cpu_regression: bool = False,
    scaling_regression: bool = False,
    note: str | None = "warm caches",
    mem_ratio: float | None = 2.5,
    cpu_ratio: float | None = 3.25,
    iqr: bool = True,
) -> ResourceProfile:
    probe = None
    if scaling:
        probe = ScalingProbe(
            param=param,
            sizes=(64, 256, 1024),
            points=(
                ScalingPoint(
                    size=64,
                    old_peak_mem_bytes=4096,
                    new_peak_mem_bytes=8192,
                    old_cpu_us=100.04,
                    new_cpu_us=200.06,
                ),
                ScalingPoint(
                    size=256,
                    old_peak_mem_bytes=16384,
                    new_peak_mem_bytes=32768,
                    old_cpu_us=400.02,
                    new_cpu_us=801.54,
                ),
                ScalingPoint(
                    size=1024,
                    old_peak_mem_bytes=65536,
                    new_peak_mem_bytes=131072,
                    old_cpu_us=1600.01,
                    new_cpu_us=3205.5,
                ),
            ),
            old_cpu_growth=1.5,
            new_cpu_growth=4.0,
            old_mem_growth=1.2,
            new_mem_growth=2.0,
            scaling_regression=scaling_regression,
        )
    return ResourceProfile(
        samples_profiled=5,
        old_peak_mem_bytes=1_048_576,
        new_peak_mem_bytes=2_097_152,
        mem_ratio=mem_ratio,
        mem_regression=mem_regression,
        old_cpu_median_us=1234.56,
        new_cpu_median_us=5678.94,
        cpu_ratio=cpu_ratio,
        cpu_regression=cpu_regression,
        old_cpu_iqr_us=100.24 if iqr else None,
        new_cpu_iqr_us=200.76 if iqr else None,
        scaling=probe,
        note=note,
    )


def _profile_receipt_data() -> dict[str, Any]:
    result = make_no_div_result("textkit/perf.py::work", resources=_make_profile())
    return to_dict(make_receipt([result]))


def test_resources_serializes_and_roundtrips() -> None:
    profile = _make_profile()
    result = make_no_div_result("textkit/perf.py::work", resources=profile)
    receipt = make_receipt([result])
    data = to_dict(receipt)
    res = data["results"][0]["resources"]
    assert res == {
        "samples_profiled": 5,
        "old_peak_mem_bytes": 1048576,
        "new_peak_mem_bytes": 2097152,
        "mem_ratio": 2.5,
        "mem_regression": False,
        "old_cpu_median_us": 1234.6,
        "new_cpu_median_us": 5678.9,
        "cpu_ratio": 3.25,
        "cpu_regression": False,
        "old_cpu_iqr_us": 100.2,
        "new_cpu_iqr_us": 200.8,
        "scaling": {
            "param": "items",
            "sizes": [64, 256, 1024],
            "points": [
                {
                    "size": 64,
                    "old_peak_mem_bytes": 4096,
                    "new_peak_mem_bytes": 8192,
                    "old_cpu_us": 100.0,
                    "new_cpu_us": 200.1,
                    "old_opcodes": None,
                    "new_opcodes": None,
                },
                {
                    "size": 256,
                    "old_peak_mem_bytes": 16384,
                    "new_peak_mem_bytes": 32768,
                    "old_cpu_us": 400.0,
                    "new_cpu_us": 801.5,
                    "old_opcodes": None,
                    "new_opcodes": None,
                },
                {
                    "size": 1024,
                    "old_peak_mem_bytes": 65536,
                    "new_peak_mem_bytes": 131072,
                    "old_cpu_us": 1600.0,
                    "new_cpu_us": 3205.5,
                    "old_opcodes": None,
                    "new_opcodes": None,
                },
            ],
            "old_cpu_growth": 1.5,
            "new_cpu_growth": 4.0,
            "old_mem_growth": 1.2,
            "new_mem_growth": 2.0,
            "scaling_regression": False,
            "old_opcode_growth": None,
            "new_opcode_growth": None,
            "old_class": None,
            "new_class": None,
            "old_r_squared": None,
            "new_r_squared": None,
            "fit_metric": None,
        },
        "old_opcodes": None,
        "new_opcodes": None,
        "opcode_ratio": None,
        "opcode_regression": False,
        "note": "warm caches",
    }
    assert validate_receipt_dict(data) == data
    assert validate_receipt_json(to_json(receipt)) == data
    rebuilt = receipt_from_dict(data)
    rt = rebuilt.results[0].resources
    assert rt is not None
    assert rt.scaling is not None
    assert rt.scaling.param == "items"
    assert rt.scaling.sizes == (64, 256, 1024)
    assert len(rt.scaling.points) == 3
    assert rt.scaling.points[0].old_cpu_us == 100.0
    assert rt.scaling.points[0].new_cpu_us == 200.1
    assert to_markdown(rebuilt) == to_markdown(receipt)


def test_resources_key_optional_for_pre_35_receipts() -> None:
    receipt = full_receipt()
    data = to_dict(receipt)
    for item in data["results"]:
        assert "resources" in item
        item.pop("resources")
    assert validate_receipt_dict(data) == data
    rebuilt = receipt_from_dict(data)
    assert all(r.resources is None for r in rebuilt.results)
    assert to_markdown(rebuilt) == to_markdown(receipt)

    explicit_null = to_dict(receipt)
    assert all(item["resources"] is None for item in explicit_null["results"])
    assert validate_receipt_dict(explicit_null) == explicit_null


def test_validate_receipt_dict_rejects_bad_resources() -> None:
    data = _profile_receipt_data()

    def expect_invalid(mutate: Any) -> None:
        bad = copy.deepcopy(data)
        mutate(bad["results"][0])
        with pytest.raises(ReceiptValidationError):
            validate_receipt_dict(bad)

    for value in ([], "x", 1, True):
        expect_invalid(lambda r, v=value: r.update({"resources": v}))

    def res_mut(mutate: Any) -> None:
        expect_invalid(lambda r: mutate(r["resources"]))

    res_mut(lambda x: x.update({"extra": 1}))
    res_mut(lambda x: x.pop("note"))
    for key, value in (
        ("samples_profiled", True),
        ("samples_profiled", -1),
        ("samples_profiled", 1.5),
        ("samples_profiled", "5"),
        ("samples_profiled", 10**12),
        ("old_peak_mem_bytes", -1),
        ("old_peak_mem_bytes", True),
        ("old_peak_mem_bytes", 10**12 + 1),
        ("new_peak_mem_bytes", -5),
        ("new_peak_mem_bytes", 1.5),
        ("mem_ratio", -0.1),
        ("mem_ratio", float("nan")),
        ("mem_ratio", float("inf")),
        ("mem_ratio", "2"),
        ("mem_ratio", True),
        ("mem_regression", 1),
        ("mem_regression", "yes"),
        ("mem_regression", None),
        ("cpu_regression", 0),
        ("cpu_regression", "false"),
        ("old_cpu_median_us", -1),
        ("old_cpu_median_us", float("nan")),
        ("new_cpu_median_us", True),
        ("new_cpu_median_us", "5"),
        ("cpu_ratio", -1),
        ("cpu_ratio", float("inf")),
        ("old_cpu_iqr_us", -0.5),
        ("new_cpu_iqr_us", float("nan")),
        ("note", 5),
        ("note", "x" * 4097),
        ("scaling", []),
        ("scaling", "x"),
    ):
        res_mut(lambda x, k=key, v=value: x.update({k: v}))

    def scaling_mut(mutate: Any) -> None:
        res_mut(lambda x: mutate(x["scaling"]))

    scaling_mut(lambda s: s.update({"extra": 1}))
    scaling_mut(lambda s: s.pop("param"))
    for key, value in (
        ("param", ""),
        ("param", "x" * 513),
        ("param", 3),
        ("sizes", "x"),
        ("sizes", [0]),
        ("sizes", [-1]),
        ("sizes", [True]),
        ("sizes", [1.5]),
        ("sizes", [10**9 + 1]),
        ("sizes", [i + 1 for i in range(17)]),
        ("sizes", [64]),
        ("points", {}),
        ("points", "x"),
        ("points", [{"size": 1}]),
    ):
        scaling_mut(lambda s, k=key, v=value: s.update({k: v}))
    scaling_mut(lambda s: s["points"].append(copy.deepcopy(s["points"][0])))
    for key in ("old_cpu_growth", "new_cpu_growth", "old_mem_growth", "new_mem_growth"):
        for value in (-1, float("nan"), float("inf"), "x", True):
            scaling_mut(lambda s, k=key, v=value: s.update({k: v}))
        scaling_mut(lambda s, k=key: s.pop(k))
    scaling_mut(lambda s: s.update({"scaling_regression": 1}))
    scaling_mut(lambda s: s.update({"scaling_regression": None}))

    def point_mut(mutate: Any) -> None:
        scaling_mut(lambda s: mutate(s["points"][0]))

    point_mut(lambda p: p.update({"extra": 1}))
    point_mut(lambda p: p.pop("size"))
    for key, value in (
        ("size", 0),
        ("size", True),
        ("size", 10**9 + 1),
        ("old_peak_mem_bytes", -1),
        ("new_peak_mem_bytes", 10**12 + 1),
        ("old_cpu_us", -1),
        ("new_cpu_us", float("nan")),
        ("new_cpu_us", True),
        ("old_cpu_us", "1"),
    ):
        point_mut(lambda p, k=key, v=value: p.update({k: v}))

    ok = copy.deepcopy(data)
    res = ok["results"][0]["resources"]
    res["scaling"] = None
    res["note"] = None
    res["mem_ratio"] = None
    res["cpu_ratio"] = None
    res["old_cpu_iqr_us"] = None
    res["new_cpu_iqr_us"] = None
    assert validate_receipt_dict(ok) == ok


def test_validate_receipt_dict_rejects_resources_on_other_verdicts() -> None:
    profile_json = _profile_receipt_data()["results"][0]["resources"]
    base = to_dict(full_receipt())
    for verdict in ("DIVERGENCE", "UNVERIFIABLE"):
        bad = copy.deepcopy(base)
        index = _result_index(bad, verdict=verdict)
        bad["results"][index]["resources"] = copy.deepcopy(profile_json)
        _expect_invalid(bad)
    bad = copy.deepcopy(base)
    index = _result_index(bad, status="skipped")
    bad["results"][index]["resources"] = copy.deepcopy(profile_json)
    _expect_invalid(bad)

    ok = copy.deepcopy(base)
    index = _result_index(ok, verdict="DIVERGENCE")
    ok["results"][index]["resources"] = None
    assert validate_receipt_dict(ok) == ok


def test_markdown_resources_clean_profile() -> None:
    result = make_no_div_result("textkit/perf.py::work", resources=_make_profile())
    md = to_markdown(make_receipt([result]))
    row = next(line for line in md.splitlines() if line.startswith("| `textkit/perf.py::work`"))
    assert "🟢 NO DIVERGENCE FOUND |" in row
    assert "(⚠️ resource)" not in row
    assert "<details><summary>🟢 <code>work</code>: 500 inputs, 94% branches</summary>" in md
    assert "Peak memory: 1 MB → 2 MB (2.5x)" in md
    assert "Median CPU: 1.2 ms → 5.7 ms (3.25x)" in md
    assert (
        "Empirical scaling (items, 64, 256, 1024): "
        "CPU growth 1.5x → 4x; memory growth 1.2x → 2x"
    ) in md
    assert "Note: warm caches" in md
    assert "⚠️" not in md
    assert md.count("<details open>") == 0


def test_markdown_resources_regression_advisory() -> None:
    profile = _make_profile(
        mem_regression=True, cpu_regression=True, scaling_regression=True
    )
    result = make_no_div_result("textkit/perf.py::work", resources=profile)
    receipt = make_receipt([result])
    md = to_markdown(receipt)
    row = next(line for line in md.splitlines() if line.startswith("| `textkit/perf.py::work`"))
    assert "🟢 NO DIVERGENCE FOUND (⚠️ resource) |" in row
    assert (
        "<details open><summary>🟢 <code>work</code>: "
        "500 inputs, 94% branches (⚠️ resource)</summary>"
    ) in md
    assert "⚠️ **Resource regression advisory:**" in md
    assert "peak memory, CPU time and empirical scaling" in md
    assert "Peak memory: 1 MB → 2 MB (2.5x)" in md
    assert to_markdown(receipt_from_dict(to_dict(receipt))) == md

    only_mem = make_no_div_result(
        "textkit/perf.py::m",
        resources=_make_profile(mem_regression=True, scaling=False),
    )
    md2 = to_markdown(make_receipt([only_mem]))
    assert "⚠️ **Resource regression advisory:** peak memory regressed" in md2
    assert "Empirical scaling" not in md2

    scaling_only = make_no_div_result(
        "textkit/perf.py::s",
        resources=_make_profile(scaling_regression=True),
    )
    md3 = to_markdown(make_receipt([scaling_only]))
    assert "⚠️ **Resource regression advisory:** empirical scaling regressed" in md3


def test_markdown_resources_minimal_profile() -> None:
    profile = _make_profile(scaling=False, note=None, mem_ratio=None, cpu_ratio=None, iqr=False)
    result = make_no_div_result("textkit/perf.py::work", resources=profile)
    md = to_markdown(make_receipt([result]))
    assert "Peak memory: 1 MB → 2 MB (—)" in md
    assert "Median CPU: 1.2 ms → 5.7 ms (—)" in md
    assert "Empirical scaling" not in md
    assert "Note:" not in md
    assert "⚠️" not in md


def test_markdown_resources_escape_param_and_note() -> None:
    profile = _make_profile(
        param="items</summary><script>alert(1)</script>",
        note="see [x](https://evil.example) ![p](https://evil.example/i.png)",
    )
    result = make_no_div_result("textkit/perf.py::work", resources=profile)
    md = to_markdown(make_receipt([result]))
    start = md.index("<summary>🟢 <code>work</code>")
    block = md[start : md.index("</details>", start)]
    assert "<script>" not in block
    assert "items&lt;/summary&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in block
    assert "Note: see &#91;x&#93;(https&#58;//evil.example)" in block
    assert "https://evil.example" not in block

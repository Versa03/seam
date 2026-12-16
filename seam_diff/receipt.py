"""Receipt rendering: JSON, Markdown, and pytest snippets. CONTRACTS section 8."""
from __future__ import annotations

import ast
import html
import json
import keyword
import math
from typing import Any

from seam_diff.codec import canon_repr, decode
from seam_diff.model import (
    DISCLAIMER,
    REASON_TEXT,
    SCHEMA,
    Coverage,
    Divergence,
    FunctionResult,
    Observation,
    Receipt,
    Strategy,
    Verdict,
    module_name,
)

MAX_VALUE_CHARS = 200
MAX_DETAIL_RESULTS = 30
MAX_BODY_CHARS = 60_000
ELLIPSIS = "…"

_FIELD_TEXT = {
    "kind": "outcome differs",
    "exc_type": "exception types differ",
    "message": "exception messages differ",
    "value": "returns differ",
    "mutation": "argument mutation differs",
}

_VERDICT_ORDER = {
    Verdict.DIVERGENCE: 0,
    Verdict.UNVERIFIABLE: 1,
    Verdict.NO_DIVERGENCE_FOUND: 2,
}

_LITERAL_ERRORS = (ValueError, SyntaxError, TypeError, MemoryError, RecursionError)


# --------------------------------------------------------------------------- JSON


def _round_or_none(value: float | None, digits: int) -> float | None:
    return None if value is None else round(float(value), digits)


def _obs_dict(obs: Observation) -> dict[str, Any]:
    return {
        "kind": obs.kind,
        "value_repr": obs.value_repr,
        "exc_type": obs.exc_type,
        "exc_msg": obs.exc_msg,
        "mutated_repr": obs.mutated_repr,
        "io_event": obs.io_event,
    }


def _coverage_dict(cov: Coverage) -> dict[str, Any]:
    return {
        "old_branch_pct": _round_or_none(cov.old_branch_pct, 1),
        "new_branch_pct": _round_or_none(cov.new_branch_pct, 1),
        "old_unreached": [{"line": b.line, "cond": b.cond} for b in cov.old_unreached],
        "tests_branch_pct": _round_or_none(cov.tests_branch_pct, 1),
    }


def _strategy_dict(strategy: Strategy) -> dict[str, Any]:
    return {
        "source": strategy.source,
        "expr": strategy.expr,
        "model": strategy.model,
        "rounds": strategy.rounds,
        "rejection_rate": None if strategy.rejection_rate is None else round(strategy.rejection_rate, 3),
        "cache_key": strategy.cache_key,
    }


def _divergence_dict(div: Divergence) -> dict[str, Any]:
    return {
        "args_repr": list(div.args_repr),
        "kwargs_repr": dict(div.kwargs_repr),
        "args_encoded": div.args_encoded,
        "field": div.field,
        "old": _obs_dict(div.old),
        "new": _obs_dict(div.new),
        "shrunk": div.shrunk,
    }


def _result_dict(result: FunctionResult) -> dict[str, Any]:
    purity = result.purity
    return {
        "id": result.pair.id,
        "path": result.pair.path,
        "old_path": result.pair.old_path,
        "qualname": result.pair.qualname,
        "status": result.pair.status,
        "verdict": result.verdict.value if result.verdict is not None else None,
        "reason": result.reason.value if result.reason is not None else None,
        "detail": result.detail,
        "inputs_run": result.inputs_run,
        "inputs_rejected": result.inputs_rejected,
        "inconclusive": result.inconclusive,
        "coverage": _coverage_dict(result.coverage) if result.coverage is not None else None,
        "strategy": _strategy_dict(result.strategy) if result.strategy is not None else None,
        "divergence": _divergence_dict(result.divergence) if result.divergence is not None else None,
        "repro": result.repro,
        "elapsed_s": round(float(result.elapsed_s), 3),
        "queued_via": result.pair.queued_via,
        "purity_flags": [
            {"code": flag.code.value, "side": flag.side, "line": flag.line, "detail": flag.detail}
            for flag in (purity.static_flags if purity is not None else ())
        ],
    }


def to_dict(receipt: Receipt) -> dict[str, Any]:
    results = sorted(receipt.results, key=lambda r: r.pair.id)
    return {
        "schema": receipt.schema,
        "tool_version": receipt.tool_version,
        "repo": receipt.repo,
        "base_sha": receipt.base_sha,
        "head_sha": receipt.head_sha,
        "seed": receipt.seed,
        "config": receipt.config.public(),
        "totals": receipt.totals,
        "results": [_result_dict(r) for r in results],
        "started_at": receipt.started_at,
        "elapsed_s": round(float(receipt.elapsed_s), 3),
    }


def to_json(receipt: Receipt) -> str:
    return json.dumps(to_dict(receipt), indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def from_json(text: str) -> dict[str, Any]:
    data = json.loads(text)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"expected schema {SCHEMA!r}")
    return data


# ------------------------------------------------------------------ snippet text


def _is_name(text: object) -> bool:
    return isinstance(text, str) and text.isidentifier() and not keyword.iskeyword(text)


def _is_dotted_name(text: object) -> bool:
    return isinstance(text, str) and all(_is_name(part) for part in text.split("."))


def _is_literal(text: str | None) -> bool:
    if text is None:
        return False
    try:
        ast.literal_eval(text)
    except _LITERAL_ERRORS:
        return False
    return True


def _parses_as_expr(text: str) -> bool:
    try:
        ast.parse(text, mode="eval")
    except _LITERAL_ERRORS:
        return False
    return True


def _is_nan_repr(text: str | None) -> bool:
    if text is None:
        return False
    stripped = text.strip()
    if stripped in {"nan", "-nan", "float('nan')", 'float("nan")', "-float('nan')", "-float(\"nan\")"}:
        return True
    try:
        value = ast.literal_eval(stripped)
    except _LITERAL_ERRORS:
        return False
    return isinstance(value, float) and math.isnan(value)


def _short_exc(exc_type: str | None) -> str | None:
    if not exc_type:
        return None
    return exc_type.rsplit(".", 1)[-1]


def _callable_name(result: FunctionResult) -> str | None:
    pair = result.pair
    if pair.callable_kind != "function":
        return None
    qualname = pair.qualname
    if not _is_name(qualname):
        return None
    return qualname


def _spread_repr(text: str) -> str:
    """Split a long string/bytes literal into adjacent chunks so a code snippet stays inside the value cap."""
    if len(text) <= MAX_VALUE_CHARS:
        return text
    try:
        value = ast.literal_eval(text)
    except _LITERAL_ERRORS:
        return text
    if isinstance(value, (str, bytes)) and len(value) > 40:
        width = 40
        pieces = [repr(value[i : i + width]) for i in range(0, len(value), width)]
        return "(" + " ".join(pieces) + ")"
    return text


def _render(text: str, spread: bool) -> str:
    return _spread_repr(text) if spread else text


def _rebuild_call(encoded: Any) -> tuple[tuple[str, ...], dict[str, str]] | None:
    if encoded is None:
        return None
    try:
        decoded = decode(encoded)
    except Exception:
        return None
    if not isinstance(decoded, (tuple, list)) or len(decoded) != 2:
        return None
    raw_args, raw_kwargs = decoded
    if not isinstance(raw_args, (tuple, list)) or not isinstance(raw_kwargs, dict):
        return None
    args = tuple(canon_repr(value) for value in raw_args)
    kwargs: dict[str, str] = {}
    for key, value in raw_kwargs.items():
        if not _is_name(key):
            return None
        kwargs[key] = canon_repr(value)
    if not all(_parses_as_expr(arg) for arg in args):
        return None
    if not all(_parses_as_expr(value) for value in kwargs.values()):
        return None
    return args, kwargs


def _valid_call(div: Divergence) -> tuple[tuple[str, ...], dict[str, str]] | None:
    args = tuple(div.args_repr)
    kwargs = dict(div.kwargs_repr)
    if (
        all(_is_literal(arg) for arg in args)
        and all(_is_literal(value) for value in kwargs.values())
        and all(_is_name(key) for key in kwargs)
    ):
        return args, kwargs
    return _rebuild_call(div.args_encoded)


def _call_args(args: tuple[str, ...], kwargs: dict[str, str], *, spread: bool) -> str:
    parts = [_render(arg, spread) for arg in args]
    parts.extend(f"{key}={_render(value, spread)}" for key, value in sorted(kwargs.items()))
    return ", ".join(parts)


def _exc_spec(exc_type: str | None, fn: str) -> tuple[str, str | None] | None:
    """(exception name, import line or None) for an exception reference; None when it cannot be imported."""
    if not exc_type or "." not in exc_type:
        return None
    module, name = exc_type.rsplit(".", 1)
    if not _is_dotted_name(module) or not _is_name(name) or name == fn:
        return None
    if module == "builtins":
        return name, None
    return name, f"from {module} import {name}"


def _type_name(value: Any) -> str | None:
    cls = type(value)
    if getattr(cls, "__module__", None) != "builtins" or not _is_name(cls.__name__):
        return None
    return cls.__name__


def _distinguish(old_value: Any, new_repr: str | None) -> tuple[tuple[str, ...], bool] | None:
    """Extra assertions for values Python compares equal: 1 vs 1.0, True vs 1, 0.0 vs -0.0.

    Returns (lines, needs_math) or None when no Python assertion tells the two apart.
    """
    if new_repr is None or not _is_literal(new_repr):
        return (), False
    new_value = ast.literal_eval(new_repr)
    if old_value != new_value:
        return (), False
    if type(old_value) is not type(new_value):
        name = _type_name(old_value)
        if name is None:
            return None
        return (f"    assert type(_seam_result) is {name}",), False
    if isinstance(old_value, float) and math.copysign(1.0, old_value) != math.copysign(1.0, new_value):
        sign = "-1.0" if math.copysign(1.0, old_value) < 0 else "1.0"
        return (f"    assert math.copysign(1, _seam_result) == {sign}",), True
    return None


def _post_state(text: str | None) -> tuple[list[Any], dict[Any, Any]] | None:
    if text is None:
        return None
    try:
        value = ast.literal_eval(text)
    except _LITERAL_ERRORS:
        return None
    if not isinstance(value, tuple) or len(value) != 2:
        return None
    post_args, post_kwargs = value
    if not isinstance(post_args, (tuple, list)) or not isinstance(post_kwargs, dict):
        return None
    return list(post_args), post_kwargs


def _return_snippet(
    fn: str,
    module: str,
    call: str,
    div: Divergence,
    *,
    spread: bool,
) -> str | None:
    old_text = div.old.value_repr
    if old_text is None:
        return None
    imports = [f"from {module} import {fn}"]
    if _is_nan_repr(old_text):
        imports.insert(0, "import math")
        body = [f"    _seam_result = {call}", "    assert math.isnan(_seam_result)"]
    else:
        if not _is_literal(old_text):
            return None
        extra = _distinguish(ast.literal_eval(old_text), div.new.value_repr)
        if extra is None:
            return None
        extra_lines, needs_math = extra
        if needs_math:
            imports.insert(0, "import math")
        body = [f"    _seam_result = {call}", f"    assert _seam_result == {_render(old_text, spread)}"]
        body.extend(extra_lines)
    header = "\n".join(imports)
    return f"{header}\n\n\ndef test_{fn}_keeps_old_behavior():\n" + "\n".join(body)


def _raise_snippet(
    fn: str,
    module: str,
    call: str,
    div: Divergence,
    *,
    with_message: bool,
) -> str | None:
    spec = _exc_spec(div.old.exc_type, fn)
    if spec is None:
        return None
    name, import_line = spec
    imports = ["import pytest"]
    if import_line is not None:
        imports.append(import_line)
    imports.append(f"from {module} import {fn}")
    if with_message:
        if div.old.exc_msg is None:
            return None
        body = [
            f"    with pytest.raises({name}) as exc_info:",
            f"        {call}",
            f"    assert str(exc_info.value) == {div.old.exc_msg!r}",
        ]
    else:
        body = [
            f"    with pytest.raises({name}) as exc_info:",
            f"        {call}",
            f"    assert type(exc_info.value) is {name}",
        ]
    header = "\n".join(imports)
    return f"{header}\n\n\ndef test_{fn}_keeps_old_behavior():\n" + "\n".join(body)


def _mutation_snippet(
    fn: str,
    module: str,
    args: tuple[str, ...],
    kwargs: dict[str, str],
    div: Divergence,
    *,
    spread: bool,
) -> str | None:
    if div.old.kind != "return":
        return None
    post = _post_state(div.old.mutated_repr)
    if post is None:
        return None
    post_args, post_kwargs = post
    if len(post_args) < len(args):
        return None
    setup: list[str] = []
    call_parts: list[str] = []
    asserts: list[str] = []
    for index, text in enumerate(args):
        local = f"arg{index}"
        setup.append(f"    {local} = {_render(text, spread)}")
        call_parts.append(local)
        asserts.append(f"    assert {local} == {_render(canon_repr(post_args[index]), spread)}")
    for key in sorted(kwargs):
        if key not in post_kwargs:
            return None
        local = f"kw_{key}"
        setup.append(f"    {local} = {_render(kwargs[key], spread)}")
        call_parts.append(f"{key}={local}")
        asserts.append(f"    assert {local} == {_render(canon_repr(post_kwargs[key]), spread)}")
    if not setup:
        return None
    body = setup + [f"    {fn}({', '.join(call_parts)})"] + asserts
    return f"from {module} import {fn}\n\n\ndef test_{fn}_keeps_old_behavior():\n" + "\n".join(body)


def _build_snippet(result: FunctionResult, *, spread: bool) -> str | None:
    if result.verdict != Verdict.DIVERGENCE or result.divergence is None:
        return None
    fn = _callable_name(result)
    if fn is None:
        return None
    div = result.divergence
    module = module_name(result.pair.path)
    if not _is_dotted_name(module):
        return None
    call_args = _valid_call(div)
    if call_args is None:
        return None
    args, kwargs = call_args
    call = f"{fn}({_call_args(args, kwargs, spread=spread)})"
    if div.field == "mutation":
        snippet = _mutation_snippet(fn, module, args, kwargs, div, spread=spread)
    elif div.old.kind == "raise":
        snippet = _raise_snippet(fn, module, call, div, with_message=div.field == "message")
    elif div.old.kind == "return":
        snippet = _return_snippet(fn, module, call, div, spread=spread)
    else:
        return None
    if snippet is None:
        return None
    try:
        compile(snippet, "<snippet>", "exec")
    except _LITERAL_ERRORS:
        return None
    return snippet


def pytest_snippet(result: FunctionResult) -> str | None:
    return _build_snippet(result, spread=False)


# ---------------------------------------------------------------- Markdown text


def _cut(text: str, limit: int = MAX_VALUE_CHARS) -> str:
    text = str(text)
    return text if len(text) <= limit else text[:limit] + ELLIPSIS


def _longest_backtick_run(text: str) -> int:
    longest = 0
    run = 0
    for char in text:
        if char == "`":
            run += 1
            longest = max(longest, run)
        else:
            run = 0
    return longest


def _inline(text: object, limit: int | None = None) -> str:
    """Inline code span. Newlines collapse and the delimiter outgrows any backtick run inside."""
    content = str(text).replace("\r", " ").replace("\n", " ")
    if limit is not None:
        content = _cut(content, limit)
    longest = _longest_backtick_run(content)
    fence = "`" * (longest + 1 if longest else 1)
    if content.startswith("`") or content.endswith("`"):
        content = f" {content} "
    return f"{fence}{content}{fence}"


def _plain(text: object) -> str:
    """Free text for an HTML/Markdown position: one line, HTML-escaped."""
    return html.escape(str(text).replace("\r", " ").replace("\n", " "), quote=False)


def _cell(text: str) -> str:
    """Table cell: one line, pipes escaped so the cell cannot split."""
    return str(text).replace("\r", " ").replace("\n", " ").replace("|", "\\|")


def _fenced(code: str) -> str:
    fence = "`" * max(3, _longest_backtick_run(code) + 1)
    return f"{fence}python\n{code}\n{fence}"


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "—"
    rounded = round(float(value), 1)
    if rounded == int(rounded):
        return f"{int(rounded)}%"
    return f"{rounded:.1f}%"


def _verdict_label(result: FunctionResult) -> str:
    if result.verdict == Verdict.DIVERGENCE:
        return "🔴 DIVERGENCE"
    if result.verdict == Verdict.NO_DIVERGENCE_FOUND:
        return "🟢 NO DIVERGENCE FOUND"
    if result.verdict == Verdict.UNVERIFIABLE:
        reason_text = _reason_text(result)
        return f"⚪ UNVERIFIABLE: {reason_text}" if reason_text else "⚪ UNVERIFIABLE"
    status = result.pair.status or "skipped"
    return f"➖ {status.upper()}"


def _reason_text(result: FunctionResult) -> str:
    if result.reason is None:
        return ""
    return REASON_TEXT.get(result.reason, "")


def _reason_code(result: FunctionResult) -> str | None:
    if result.reason is None:
        return None
    return result.reason.value if hasattr(result.reason, "value") else str(result.reason)


def _sort_key(result: FunctionResult) -> tuple[int, str]:
    return (_VERDICT_ORDER.get(result.verdict, 3), result.pair.id)


def _coverage_cell(result: FunctionResult) -> str:
    cov = result.coverage
    if cov is None:
        return ""
    if cov.old_branch_pct is None and cov.new_branch_pct is None:
        return ""
    return f"{_fmt_pct(cov.old_branch_pct)} → {_fmt_pct(cov.new_branch_pct)}"


def _table_row(result: FunctionResult) -> str:
    inputs = str(result.inputs_run) if result.inputs_run else ""
    return (
        f"| {_cell(_inline(result.pair.id))} | {_cell(_plain(_verdict_label(result)))}"
        f" | {inputs} | {_cell(_coverage_cell(result))} |"
    )


def _call_form(result: FunctionResult) -> str:
    div = result.divergence
    assert div is not None
    parts = [_cut(arg) for arg in div.args_repr]
    parts.extend(f"{key}={_cut(value)}" for key, value in sorted(div.kwargs_repr.items()))
    return f"{result.pair.qualname}({', '.join(parts)})"


def _render_obs(obs: Observation, field: str) -> str:
    if obs.kind == "return":
        value = obs.value_repr if obs.value_repr is not None else "None"
        return f"returns {_inline(value, MAX_VALUE_CHARS)}"
    if obs.kind == "raise":
        exc = _short_exc(obs.exc_type) or "an exception"
        if field == "message" and obs.exc_msg is not None:
            described = f"{exc}: {obs.exc_msg}"
            return f"raises {_inline(described, MAX_VALUE_CHARS)}"
        return f"raises {_inline(exc)}"
    if obs.kind == "timeout":
        return "timed out"
    if obs.kind == "crash":
        return "crashed"
    if obs.kind == "io":
        return f"did IO {_inline(obs.io_event or 'unknown event', MAX_VALUE_CHARS)}"
    return f"outcome {_inline(_cut(str(obs.kind)))}"


def _render_strategy(strategy: Strategy | None) -> str | None:
    if strategy is None:
        return None
    notes: list[str] = []
    label = strategy.model or strategy.source
    if label:
        notes.append(_plain(label))
    if strategy.rounds:
        notes.append(f"{strategy.rounds} round" + ("" if strategy.rounds == 1 else "s"))
    suffix = f" ({', '.join(notes)})" if notes else ""
    return f"Strategy: {_inline(_cut(strategy.expr))}{suffix}"


def _details_block(result: FunctionResult) -> str:
    qual = _plain(result.pair.qualname)
    div = result.divergence
    if result.verdict == Verdict.DIVERGENCE and div is not None:
        summary_text = _FIELD_TEXT.get(div.field, f"{_plain(div.field)} differs")
        lines = [f"<details open><summary>🔴 <code>{qual}</code>: {summary_text}</summary>", ""]
        lines.append(f"Input: {_inline(_call_form(result))}")
        lines.append(f"Old: {_render_obs(div.old, div.field)}")
        lines.append(f"New: {_render_obs(div.new, div.field)}")
        if div.field == "mutation" or (
            div.old.mutated_repr != div.new.mutated_repr
            and (div.old.mutated_repr is not None or div.new.mutated_repr is not None)
        ):
            old_mut = div.old.mutated_repr if div.old.mutated_repr is not None else "None"
            new_mut = div.new.mutated_repr if div.new.mutated_repr is not None else "None"
            lines.append(f"Old args after call: {_inline(old_mut, MAX_VALUE_CHARS)}")
            lines.append(f"New args after call: {_inline(new_mut, MAX_VALUE_CHARS)}")
        lines.append(f"Field: {_inline(div.field)}")
        if not div.shrunk:
            lines.append("Shrink: unshrunk")
        strategy_line = _render_strategy(result.strategy)
        if strategy_line is not None:
            lines.append(strategy_line)
        repro = result.repro or f"seam repro --receipt receipt.json --fn {result.pair.id}"
        lines.append(f"Repro: {_inline(_cut(repro))}")
        snippet = _build_snippet(result, spread=True)
        if snippet is not None:
            lines.append("")
            lines.append(_fenced(snippet))
        lines.append("</details>")
        return "\n".join(lines)

    if result.verdict == Verdict.NO_DIVERGENCE_FOUND:
        shown_pct = None
        if result.coverage is not None:
            shown_pct = result.coverage.old_branch_pct
            if shown_pct is None:
                shown_pct = result.coverage.new_branch_pct
        summary = f"{result.inputs_run} inputs"
        if shown_pct is not None:
            summary += f", {_fmt_pct(shown_pct)} branches"
        lines = [f"<details><summary>🟢 <code>{qual}</code>: {summary}</summary>", ""]
        lines.append(
            f"Inputs: {result.inputs_run} run, {result.inputs_rejected} rejected, {result.inconclusive} inconclusive"
        )
    elif result.verdict == Verdict.UNVERIFIABLE:
        reason_text = _reason_text(result)
        summary = f"⚪ <code>{qual}</code>: {_plain(reason_text)}" if reason_text else f"⚪ <code>{qual}</code>"
        lines = [f"<details><summary>{summary}</summary>", ""]
        code = _reason_code(result)
        if code is not None:
            line = f"Reason: {_inline(code)}"
            if reason_text:
                line += f": {_plain(reason_text)}"
            lines.append(line)
        if result.detail:
            lines.append(f"Detail: {_plain(_cut(result.detail))}")
        lines.append(
            f"Inputs: {result.inputs_run} run, {result.inputs_rejected} rejected, {result.inconclusive} inconclusive"
        )
    elif result.verdict == Verdict.DIVERGENCE:
        lines = [f"<details><summary>🔴 <code>{qual}</code>: no details</summary>", ""]
        lines.append("No divergence details recorded.")
    else:
        status = _plain(result.pair.status or "skipped")
        if result.pair.status == "skipped":
            lines = [f"<details><summary>➖ <code>{qual}</code>: skipped</summary>", ""]
            lines.append("Unchanged function; not run.")
        else:
            lines = [f"<details><summary>➖ <code>{qual}</code>: {status}</summary>", ""]
            lines.append(f"Status: {status}; no verdict.")
    if result.verdict in (Verdict.NO_DIVERGENCE_FOUND, Verdict.UNVERIFIABLE) and result.coverage is not None:
        cov = result.coverage
        if cov.old_branch_pct is not None or cov.new_branch_pct is not None:
            lines.append(f"Branch coverage: {_fmt_pct(cov.old_branch_pct)} old → {_fmt_pct(cov.new_branch_pct)} new")
        if cov.tests_branch_pct is not None:
            lines.append(f"Tests branch coverage: {_fmt_pct(cov.tests_branch_pct)}")
        for branch in cov.old_unreached[:5]:
            lines.append(f"Unreached branch: line {branch.line} {_inline(branch.cond, MAX_VALUE_CHARS)}")
    if result.pair.queued_via and result.verdict is None:
        lines.append(f"Queued via: {_inline(result.pair.queued_via)}")
    lines.append("</details>")
    return "\n".join(lines)


def _totals_line(receipt: Receipt) -> str:
    totals = receipt.totals
    div = totals.get("divergence", 0)
    noun = "divergence" if div == 1 else "divergences"
    seconds = f"{receipt.elapsed_s:.0f} s"
    return (
        f"**{div} {noun}** · {totals.get('no_divergence_found', 0)} no divergence found · "
        f"{totals.get('unverifiable', 0)} unverifiable · {totals.get('skipped', 0)} skipped · {seconds}"
    )


def _cap_body(text: str, tail_lines: list[str]) -> str:
    """Last-resort cap: keep the body strictly under MAX_BODY_CHARS and always keep the footer."""
    tail = "\n" + "\n".join(tail_lines) + "\n"
    budget = max(0, MAX_BODY_CHARS - len(tail) - 2)
    return text[:budget] + "\n" + tail


def to_markdown(receipt: Receipt) -> str:
    ordered = sorted(receipt.results, key=_sort_key)
    head_lines = [
        "<!-- seam:v1 -->",
        f"## Behavior Receipt · `{receipt.base_sha[:7]}` → `{receipt.head_sha[:7]}`",
        "",
        _totals_line(receipt),
        "",
        "| Function | Verdict | Inputs | Branch cov (old→new) |",
        "|---|---|---|---|",
    ]
    rows = [_table_row(r) for r in ordered]
    blocks = [_details_block(r) for r in ordered] if len(ordered) <= MAX_DETAIL_RESULTS else []
    tail_lines = ["---", DISCLAIMER, f"Seed {receipt.seed} · seam {receipt.tool_version}"]

    def assemble(row_lines: list[str], detail_blocks: list[str], note: list[str] | None = None) -> str:
        parts = list(head_lines)
        parts.extend(row_lines)
        if note:
            parts.extend(note)
        if detail_blocks:
            parts.append("")
            parts.append("\n\n".join(detail_blocks))
        parts.append("")
        parts.extend(tail_lines)
        return "\n".join(parts) + "\n"

    text = assemble(rows, blocks)
    if len(text) < MAX_BODY_CHARS:
        return text

    while blocks:
        blocks.pop()
        text = assemble(rows, blocks)
        if len(text) < MAX_BODY_CHARS:
            return text

    kept_rows = list(rows)
    note: list[str] = []
    while len(kept_rows) > 1:
        kept_rows.pop()
        note = [f"| … {len(rows) - len(kept_rows)} more rows; see receipt.json | | | |"]
        text = assemble(kept_rows, [], note)
        if len(text) < MAX_BODY_CHARS:
            return text

    return _cap_body(assemble(kept_rows, [], note), tail_lines)

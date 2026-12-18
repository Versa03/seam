"""Receipt rendering: JSON, Markdown, and pytest snippets. CONTRACTS section 8."""
from __future__ import annotations

import ast
import datetime
import html
import ipaddress
import json
import keyword
import math
import pathlib
import re
import uuid
from decimal import Decimal
from fractions import Fraction
from typing import Any, NoReturn

from seam_diff.codec import CodecError, canon_repr, decode, validate_encoded
from seam_diff.model import (
    DISCLAIMER,
    REASON_TEXT,
    SCHEMA,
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
    Strategy,
    UnreachedBranch,
    Verdict,
    module_name,
)

MARKER = "<!-- seam:v1 -->"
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


def _scaling_dict(scaling: ScalingProbe) -> dict[str, Any]:
    return {
        "param": scaling.param,
        "sizes": [int(size) for size in scaling.sizes],
        "points": [
            {
                "size": int(point.size),
                "old_peak_mem_bytes": int(point.old_peak_mem_bytes),
                "new_peak_mem_bytes": int(point.new_peak_mem_bytes),
                "old_cpu_us": round(float(point.old_cpu_us), 1),
                "new_cpu_us": round(float(point.new_cpu_us), 1),
                "old_opcodes": point.old_opcodes,
                "new_opcodes": point.new_opcodes,
            }
            for point in scaling.points
        ],
        "old_cpu_growth": _round_or_none(scaling.old_cpu_growth, 2),
        "new_cpu_growth": _round_or_none(scaling.new_cpu_growth, 2),
        "old_mem_growth": _round_or_none(scaling.old_mem_growth, 2),
        "new_mem_growth": _round_or_none(scaling.new_mem_growth, 2),
        "scaling_regression": scaling.scaling_regression,
        "old_opcode_growth": _round_or_none(scaling.old_opcode_growth, 2),
        "new_opcode_growth": _round_or_none(scaling.new_opcode_growth, 2),
        "old_class": scaling.old_class,
        "new_class": scaling.new_class,
        "old_r_squared": _round_or_none(scaling.old_r_squared, 4),
        "new_r_squared": _round_or_none(scaling.new_r_squared, 4),
        "fit_metric": scaling.fit_metric,
    }


def _resources_dict(res: ResourceProfile) -> dict[str, Any]:
    return {
        "samples_profiled": res.samples_profiled,
        "old_peak_mem_bytes": res.old_peak_mem_bytes,
        "new_peak_mem_bytes": res.new_peak_mem_bytes,
        "mem_ratio": _round_or_none(res.mem_ratio, 2),
        "mem_regression": res.mem_regression,
        "old_cpu_median_us": round(float(res.old_cpu_median_us), 1),
        "new_cpu_median_us": round(float(res.new_cpu_median_us), 1),
        "cpu_ratio": _round_or_none(res.cpu_ratio, 2),
        "cpu_regression": res.cpu_regression,
        "old_cpu_iqr_us": _round_or_none(res.old_cpu_iqr_us, 1),
        "new_cpu_iqr_us": _round_or_none(res.new_cpu_iqr_us, 1),
        "old_opcodes": res.old_opcodes,
        "new_opcodes": res.new_opcodes,
        "opcode_ratio": _round_or_none(res.opcode_ratio, 2),
        "opcode_regression": res.opcode_regression,
        "scaling": _scaling_dict(res.scaling) if res.scaling is not None else None,
        "note": res.note,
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
        "resources": _resources_dict(result.resources) if result.resources is not None else None,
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


# ------------------------------------------------------------- strict validation


class ReceiptValidationError(ValueError):
    pass


MAX_RESULTS = 500
MAX_ENCODED_DEPTH = 32
MAX_ENCODED_NODES = 100_000
MAX_ENCODED_STRING = 100_000
MAX_COLLECTION_ITEMS = 10_000
MAX_SHORT_CHARS = 512
MAX_TEXT_CHARS = 4096
MAX_COUNT = 10**9
MAX_SEED_BITS = 128

_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")

_TOP_KEYS = frozenset(
    {
        "schema",
        "tool_version",
        "repo",
        "base_sha",
        "head_sha",
        "seed",
        "config",
        "totals",
        "results",
        "started_at",
        "elapsed_s",
    }
)
_CONFIG_KEYS = frozenset({"max_examples", "time_budget_s", "timeout_s", "float_tol", "compare_messages"})
_TOTAL_KEYS = frozenset({"divergence", "no_divergence_found", "unverifiable", "skipped"})
_RESULT_KEYS = frozenset(
    {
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
        "purity_flags",
    }
)
_RESULT_OPTIONAL_KEYS = frozenset({"resources"})
_COVERAGE_KEYS = frozenset({"old_branch_pct", "new_branch_pct", "old_unreached", "tests_branch_pct"})
_UNREACHED_KEYS = frozenset({"line", "cond"})
_STRATEGY_KEYS = frozenset({"source", "expr", "model", "rounds", "rejection_rate", "cache_key"})
_DIVERGENCE_KEYS = frozenset({"args_repr", "kwargs_repr", "args_encoded", "field", "old", "new", "shrunk"})
_OBS_KEYS = frozenset({"kind", "value_repr", "exc_type", "exc_msg", "mutated_repr", "io_event"})
_PURITY_FLAG_KEYS = frozenset({"code", "side", "line", "detail"})
_RESOURCE_KEYS = frozenset(
    {
        "samples_profiled",
        "old_peak_mem_bytes",
        "new_peak_mem_bytes",
        "mem_ratio",
        "mem_regression",
        "old_cpu_median_us",
        "new_cpu_median_us",
        "cpu_ratio",
        "cpu_regression",
        "old_cpu_iqr_us",
        "new_cpu_iqr_us",
        "scaling",
        "note",
    }
)
_SCALING_KEYS = frozenset(
    {
        "param",
        "sizes",
        "points",
        "old_cpu_growth",
        "new_cpu_growth",
        "old_mem_growth",
        "new_mem_growth",
        "scaling_regression",
    }
)
_SCALING_POINT_KEYS = frozenset({"size", "old_peak_mem_bytes", "new_peak_mem_bytes", "old_cpu_us", "new_cpu_us"})
_RESOURCE_OPTIONAL_KEYS = frozenset({"old_opcodes", "new_opcodes", "opcode_ratio", "opcode_regression"})
_SCALING_OPTIONAL_KEYS = frozenset(
    {
        "old_opcode_growth",
        "new_opcode_growth",
        "old_class",
        "new_class",
        "old_r_squared",
        "new_r_squared",
        "fit_metric",
    }
)
_SCALING_POINT_OPTIONAL_KEYS = frozenset({"old_opcodes", "new_opcodes"})
MAX_MEMORY_BYTES = 10**12
MAX_OPCODES = 10**12
MAX_SCALING_ITEMS = 16

_COMPLEXITY_CLASSES = frozenset({"O(1)", "O(log n)", "O(n)", "O(n log n)", "O(n^2)", "O(n^3+)"})
_FIT_METRICS = frozenset({"opcodes", "cpu_us"})

_STATUSES = frozenset({"modified", "moved", "new", "deleted", "skipped"})
_NO_VERDICT_STATUSES = frozenset({"skipped", "new", "deleted"})
_VERDICTS = frozenset(v.value for v in Verdict)
_REASONS = frozenset(r.value for r in Reason)
_STRATEGY_SOURCES = frozenset({"from_type", "override", "mixed", "model"})
_DIVERGENCE_FIELDS = frozenset({"kind", "exc_type", "message", "value", "mutation"})
_OBS_KINDS = frozenset({"return", "raise", "timeout", "crash", "io"})
_PURITY_CODES = frozenset({Reason.IO_STATIC.value, Reason.TIME_OR_RANDOM.value, Reason.GLOBAL_STATE.value})


def _fail(message: str) -> NoReturn:
    raise ReceiptValidationError(message)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value.bit_length() <= 1024
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def _require_dict(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail(f"{where} must be an object")
    return value


def _describe_key(key: Any) -> str:
    if isinstance(key, str):
        return repr(key)
    return f"<{type(key).__name__}>"


def _check_exact_keys(
    obj: dict[Any, Any], expected: frozenset[str], where: str, *, optional: frozenset[str] = frozenset()
) -> None:
    keys = set(obj.keys())
    missing = sorted(expected - keys)
    extra = sorted(_describe_key(key) for key in keys - expected - optional)
    if missing:
        _fail(f"{where} is missing key(s): {', '.join(missing)}")
    if extra:
        _fail(f"{where} has unknown key(s): {', '.join(extra)}")


def _require_str(
    obj: dict[str, Any],
    key: str,
    where: str,
    *,
    non_empty: bool = False,
    max_len: int | None = None,
) -> str:
    value = obj.get(key)
    if not isinstance(value, str):
        _fail(f"{where}.{key} must be a string")
    if non_empty and not value:
        _fail(f"{where}.{key} must not be empty")
    if max_len is not None and len(value) > max_len:
        _fail(f"{where}.{key} exceeds {max_len} characters")
    return value


def _optional_str(
    obj: dict[str, Any],
    key: str,
    where: str,
    *,
    non_empty: bool = False,
    max_len: int | None = None,
) -> str | None:
    value = obj.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        _fail(f"{where}.{key} must be null or a string")
    if non_empty and not value:
        _fail(f"{where}.{key} must not be empty")
    if max_len is not None and len(value) > max_len:
        _fail(f"{where}.{key} exceeds {max_len} characters")
    return value


def _require_bool(obj: dict[str, Any], key: str, where: str) -> bool:
    value = obj.get(key)
    if not isinstance(value, bool):
        _fail(f"{where}.{key} must be a boolean")
    return value


def _require_int(
    obj: dict[str, Any],
    key: str,
    where: str,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
    max_bits: int | None = None,
) -> int:
    value = obj.get(key)
    if not _is_int(value):
        _fail(f"{where}.{key} must be an integer")
    if min_value is not None and value < min_value:
        _fail(f"{where}.{key} must be >= {min_value}")
    if max_value is not None and value > max_value:
        _fail(f"{where}.{key} must be <= {max_value}")
    if max_bits is not None and value.bit_length() > max_bits:
        _fail(f"{where}.{key} must fit within {max_bits} bits")
    return value


def _require_number(
    obj: dict[str, Any],
    key: str,
    where: str,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
) -> float | int:
    value = obj.get(key)
    if not _is_finite_number(value):
        _fail(f"{where}.{key} must be a finite number")
    if min_value is not None and value < min_value:
        _fail(f"{where}.{key} must be >= {min_value}")
    if max_value is not None and value > max_value:
        _fail(f"{where}.{key} must be <= {max_value}")
    return value


def _validate_config(value: Any) -> None:
    cfg = _require_dict(value, "config")
    _check_exact_keys(cfg, _CONFIG_KEYS, "config")
    _require_int(cfg, "max_examples", "config", min_value=0, max_value=MAX_COUNT)
    _require_number(cfg, "time_budget_s", "config", min_value=0)
    _require_number(cfg, "timeout_s", "config", min_value=0)
    tol = cfg.get("float_tol")
    if tol is not None:
        if not _is_finite_number(tol):
            _fail("config.float_tol must be null or a finite number")
        if tol < 0:
            _fail("config.float_tol must be >= 0")
    _require_bool(cfg, "compare_messages", "config")


def _validate_encoded(value: Any) -> None:
    try:
        validate_encoded(
            value,
            max_depth=MAX_ENCODED_DEPTH,
            max_nodes=MAX_ENCODED_NODES,
            max_string=MAX_ENCODED_STRING,
        )
    except CodecError as exc:
        _fail(f"divergence.args_encoded: {exc}")


def _validate_observation(value: Any, where: str) -> None:
    obs = _require_dict(value, where)
    _check_exact_keys(obs, _OBS_KEYS, where)
    kind = obs.get("kind")
    if not isinstance(kind, str) or kind not in _OBS_KINDS:
        _fail(f"{where}.kind is invalid")
    for key in ("value_repr", "exc_type", "exc_msg", "mutated_repr", "io_event"):
        _optional_str(obs, key, where, max_len=MAX_TEXT_CHARS)


def _validate_coverage(value: Any, where: str) -> None:
    cov = _require_dict(value, where)
    _check_exact_keys(cov, _COVERAGE_KEYS, where)
    for key in ("old_branch_pct", "new_branch_pct", "tests_branch_pct"):
        pct = cov.get(key)
        if pct is None:
            continue
        if not _is_finite_number(pct):
            _fail(f"{where}.{key} must be null or a finite number")
        if pct < 0 or pct > 100:
            _fail(f"{where}.{key} must be between 0 and 100")
    unreached = cov.get("old_unreached")
    if not isinstance(unreached, list):
        _fail(f"{where}.old_unreached must be a list")
    if len(unreached) > MAX_COLLECTION_ITEMS:
        _fail(f"{where}.old_unreached has too many entries")
    for index, item in enumerate(unreached):
        item_where = f"{where}.old_unreached[{index}]"
        entry = _require_dict(item, item_where)
        _check_exact_keys(entry, _UNREACHED_KEYS, item_where)
        _require_int(entry, "line", item_where, min_value=1, max_value=MAX_COUNT)
        _require_str(entry, "cond", item_where, max_len=MAX_TEXT_CHARS)


def _validate_strategy(value: Any, where: str) -> None:
    strategy = _require_dict(value, where)
    _check_exact_keys(strategy, _STRATEGY_KEYS, where)
    source = strategy.get("source")
    if not isinstance(source, str) or source not in _STRATEGY_SOURCES:
        _fail(f"{where}.source is invalid")
    _require_str(strategy, "expr", where, max_len=MAX_TEXT_CHARS)
    _optional_str(strategy, "model", where, max_len=MAX_TEXT_CHARS)
    _require_int(strategy, "rounds", where, min_value=0, max_value=MAX_COUNT)
    rate = strategy.get("rejection_rate")
    if rate is not None:
        if not _is_finite_number(rate):
            _fail(f"{where}.rejection_rate must be null or a finite number")
        if rate < 0 or rate > 1:
            _fail(f"{where}.rejection_rate must be between 0 and 1")
    _optional_str(strategy, "cache_key", where, max_len=MAX_TEXT_CHARS)


def _validate_divergence(value: Any, where: str) -> None:
    div = _require_dict(value, where)
    _check_exact_keys(div, _DIVERGENCE_KEYS, where)
    args_repr = div.get("args_repr")
    if not isinstance(args_repr, list):
        _fail(f"{where}.args_repr must be a list")
    if len(args_repr) > MAX_COLLECTION_ITEMS:
        _fail(f"{where}.args_repr has too many entries")
    for index, item in enumerate(args_repr):
        if not isinstance(item, str):
            _fail(f"{where}.args_repr[{index}] must be a string")
        if len(item) > MAX_TEXT_CHARS:
            _fail(f"{where}.args_repr[{index}] exceeds {MAX_TEXT_CHARS} characters")
    kwargs_repr = div.get("kwargs_repr")
    if not isinstance(kwargs_repr, dict):
        _fail(f"{where}.kwargs_repr must be an object")
    if len(kwargs_repr) > MAX_COLLECTION_ITEMS:
        _fail(f"{where}.kwargs_repr has too many entries")
    for key, item in kwargs_repr.items():
        if not isinstance(key, str):
            _fail(f"{where}.kwargs_repr keys must be strings")
        if len(key) > MAX_TEXT_CHARS:
            _fail(f"{where}.kwargs_repr contains an oversized key")
        if not isinstance(item, str):
            _fail(f"{where}.kwargs_repr[{key!r}] must be a string")
        if len(item) > MAX_TEXT_CHARS:
            _fail(f"{where}.kwargs_repr[{key!r}] exceeds {MAX_TEXT_CHARS} characters")
    _validate_encoded(div.get("args_encoded"))
    field = div.get("field")
    if not isinstance(field, str) or field not in _DIVERGENCE_FIELDS:
        _fail(f"{where}.field is invalid")
    _validate_observation(div.get("old"), f"{where}.old")
    _validate_observation(div.get("new"), f"{where}.new")
    _require_bool(div, "shrunk", where)


def _optional_number(
    obj: dict[str, Any],
    key: str,
    where: str,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
) -> None:
    value = obj.get(key)
    if value is None:
        return
    if not _is_finite_number(value):
        _fail(f"{where}.{key} must be null or a finite number")
    if min_value is not None and value < min_value:
        _fail(f"{where}.{key} must be >= {min_value}")
    if max_value is not None and value > max_value:
        _fail(f"{where}.{key} must be <= {max_value}")


def _optional_int(
    obj: dict[str, Any],
    key: str,
    where: str,
    *,
    min_value: int = 0,
    max_value: int = MAX_OPCODES,
) -> None:
    value = obj.get(key)
    if value is None:
        return
    if not _is_int(value):
        _fail(f"{where}.{key} must be null or an integer")
    if value < min_value:
        _fail(f"{where}.{key} must be >= {min_value}")
    if value > max_value:
        _fail(f"{where}.{key} must be <= {max_value}")


def _optional_bool(obj: dict[str, Any], key: str, where: str) -> None:
    value = obj.get(key)
    if value is not None and not isinstance(value, bool):
        _fail(f"{where}.{key} must be null or a boolean")


def _optional_choice(
    obj: dict[str, Any],
    key: str,
    where: str,
    choices: frozenset[str],
) -> None:
    value = obj.get(key)
    if value is None:
        return
    if not isinstance(value, str) or value not in choices:
        _fail(f"{where}.{key} is invalid")


def _validate_scaling(value: Any, where: str) -> None:
    scaling = _require_dict(value, where)
    _check_exact_keys(scaling, _SCALING_KEYS, where, optional=_SCALING_OPTIONAL_KEYS)
    _require_str(scaling, "param", where, non_empty=True, max_len=MAX_SHORT_CHARS)
    sizes = scaling.get("sizes")
    if not isinstance(sizes, list):
        _fail(f"{where}.sizes must be a list")
    if len(sizes) > MAX_SCALING_ITEMS:
        _fail(f"{where}.sizes has too many entries")
    for index, size in enumerate(sizes):
        if not _is_int(size) or size <= 0 or size > MAX_COUNT:
            _fail(f"{where}.sizes[{index}] must be a positive integer")
    points = scaling.get("points")
    if not isinstance(points, list):
        _fail(f"{where}.points must be a list")
    if len(points) > MAX_SCALING_ITEMS:
        _fail(f"{where}.points has too many entries")
    if len(points) > len(sizes):
        _fail(f"{where}.points must not exceed sizes")
    for index, item in enumerate(points):
        point_where = f"{where}.points[{index}]"
        point = _require_dict(item, point_where)
        _check_exact_keys(point, _SCALING_POINT_KEYS, point_where, optional=_SCALING_POINT_OPTIONAL_KEYS)
        _require_int(point, "size", point_where, min_value=1, max_value=MAX_COUNT)
        for key in ("old_peak_mem_bytes", "new_peak_mem_bytes"):
            _require_int(point, key, point_where, min_value=0, max_value=MAX_MEMORY_BYTES)
        for key in ("old_cpu_us", "new_cpu_us"):
            _require_number(point, key, point_where, min_value=0)
        for key in ("old_opcodes", "new_opcodes"):
            _optional_int(point, key, point_where)
    for key in ("old_cpu_growth", "new_cpu_growth", "old_mem_growth", "new_mem_growth"):
        _optional_number(scaling, key, where, min_value=0)
    _require_bool(scaling, "scaling_regression", where)
    for key in ("old_opcode_growth", "new_opcode_growth"):
        _optional_number(scaling, key, where, min_value=0)
    for key in ("old_class", "new_class"):
        _optional_choice(scaling, key, where, _COMPLEXITY_CLASSES)
    for key in ("old_r_squared", "new_r_squared"):
        _optional_number(scaling, key, where, min_value=0, max_value=1)
    _optional_choice(scaling, "fit_metric", where, _FIT_METRICS)


def _validate_resources(value: Any, where: str) -> None:
    res = _require_dict(value, where)
    _check_exact_keys(res, _RESOURCE_KEYS, where, optional=_RESOURCE_OPTIONAL_KEYS)
    _require_int(res, "samples_profiled", where, min_value=0, max_value=MAX_COUNT)
    for key in ("old_peak_mem_bytes", "new_peak_mem_bytes"):
        _require_int(res, key, where, min_value=0, max_value=MAX_MEMORY_BYTES)
    _optional_number(res, "mem_ratio", where, min_value=0)
    _optional_number(res, "cpu_ratio", where, min_value=0)
    _require_bool(res, "mem_regression", where)
    _require_bool(res, "cpu_regression", where)
    _require_number(res, "old_cpu_median_us", where, min_value=0)
    _require_number(res, "new_cpu_median_us", where, min_value=0)
    _optional_number(res, "old_cpu_iqr_us", where, min_value=0)
    _optional_number(res, "new_cpu_iqr_us", where, min_value=0)
    _optional_int(res, "old_opcodes", where)
    _optional_int(res, "new_opcodes", where)
    _optional_number(res, "opcode_ratio", where, min_value=0)
    _optional_bool(res, "opcode_regression", where)
    scaling = res.get("scaling")
    if scaling is not None:
        _validate_scaling(scaling, f"{where}.scaling")
    _optional_str(res, "note", where, max_len=MAX_TEXT_CHARS)


def _validate_purity_flags(value: Any, where: str) -> None:
    if not isinstance(value, list):
        _fail(f"{where} must be a list")
    if len(value) > MAX_COLLECTION_ITEMS:
        _fail(f"{where} has too many entries")
    for index, item in enumerate(value):
        flag_where = f"{where}[{index}]"
        flag = _require_dict(item, flag_where)
        _check_exact_keys(flag, _PURITY_FLAG_KEYS, flag_where)
        code = flag.get("code")
        if not isinstance(code, str) or code not in _PURITY_CODES:
            _fail(f"{flag_where}.code is invalid")
        side = flag.get("side")
        if not isinstance(side, str) or side not in ("old", "new"):
            _fail(f"{flag_where}.side is invalid")
        _require_int(flag, "line", flag_where, min_value=1, max_value=MAX_COUNT)
        _require_str(flag, "detail", flag_where, max_len=MAX_TEXT_CHARS)


def _validate_result(value: Any, index: int) -> tuple[str, str | None]:
    where = f"results[{index}]"
    result = _require_dict(value, where)
    _check_exact_keys(result, _RESULT_KEYS, where, optional=_RESULT_OPTIONAL_KEYS)
    _require_str(result, "id", where, non_empty=True, max_len=MAX_SHORT_CHARS)
    _require_str(result, "path", where, non_empty=True, max_len=MAX_SHORT_CHARS)
    _optional_str(result, "old_path", where, non_empty=True, max_len=MAX_SHORT_CHARS)
    _require_str(result, "qualname", where, non_empty=True, max_len=MAX_SHORT_CHARS)
    status = result.get("status")
    if not isinstance(status, str) or status not in _STATUSES:
        _fail(f"{where}.status is invalid")
    verdict = result.get("verdict")
    if verdict is not None and (not isinstance(verdict, str) or verdict not in _VERDICTS):
        _fail(f"{where}.verdict is invalid")
    reason = result.get("reason")
    if reason is not None and (not isinstance(reason, str) or reason not in _REASONS):
        _fail(f"{where}.reason is invalid")
    _optional_str(result, "detail", where, max_len=MAX_TEXT_CHARS)
    for key in ("inputs_run", "inputs_rejected", "inconclusive"):
        _require_int(result, key, where, min_value=0, max_value=MAX_COUNT)
    coverage = result.get("coverage")
    if coverage is not None:
        _validate_coverage(coverage, f"{where}.coverage")
    strategy = result.get("strategy")
    if strategy is not None:
        _validate_strategy(strategy, f"{where}.strategy")
    divergence = result.get("divergence")
    if divergence is not None:
        _validate_divergence(divergence, f"{where}.divergence")
    _optional_str(result, "repro", where, max_len=MAX_TEXT_CHARS)
    _require_number(result, "elapsed_s", where, min_value=0)
    _optional_str(result, "queued_via", where, non_empty=True, max_len=MAX_TEXT_CHARS)
    _validate_purity_flags(result.get("purity_flags"), f"{where}.purity_flags")
    resources = result.get("resources")
    if resources is not None:
        _validate_resources(resources, f"{where}.resources")

    if status in _NO_VERDICT_STATUSES and verdict is not None:
        _fail(f"{where}.verdict must be null when status is {status!r}")
    if status not in _NO_VERDICT_STATUSES and verdict is None:
        _fail(f"{where}.verdict must be set when status is {status!r}")
    if verdict == Verdict.UNVERIFIABLE.value:
        if reason is None:
            _fail(f"{where}.reason must be set when verdict is UNVERIFIABLE")
    elif reason is not None:
        _fail(f"{where}.reason must be null unless verdict is UNVERIFIABLE")
    if divergence is not None and verdict != Verdict.DIVERGENCE.value:
        _fail(f"{where}.divergence is only allowed when verdict is DIVERGENCE")
    if resources is not None and verdict != Verdict.NO_DIVERGENCE_FOUND.value:
        _fail(f"{where}.resources is only allowed when verdict is NO_DIVERGENCE_FOUND")
    return status, verdict


def _validate_receipt(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        _fail("receipt must be a JSON object")
    _check_exact_keys(data, _TOP_KEYS, "receipt")
    schema = data.get("schema")
    if not isinstance(schema, str) or schema != SCHEMA:
        _fail(f"receipt.schema must equal {SCHEMA!r}")
    _require_str(data, "tool_version", "receipt", non_empty=True, max_len=64)
    _require_str(data, "repo", "receipt", non_empty=True, max_len=200)
    for key in ("base_sha", "head_sha"):
        sha = data.get(key)
        if not isinstance(sha, str) or _SHA_RE.fullmatch(sha) is None:
            _fail(f"receipt.{key} must be 7-64 hexadecimal characters")
    _require_int(data, "seed", "receipt", max_bits=MAX_SEED_BITS)
    _validate_config(data.get("config"))
    totals = _require_dict(data.get("totals"), "totals")
    _check_exact_keys(totals, _TOTAL_KEYS, "totals")
    total_values = {
        key: _require_int(totals, key, "totals", min_value=0, max_value=MAX_COUNT) for key in _TOTAL_KEYS
    }
    results = data.get("results")
    if not isinstance(results, list):
        _fail("receipt.results must be a list")
    if len(results) > MAX_RESULTS:
        _fail(f"receipt.results must have at most {MAX_RESULTS} entries")
    counts = {"divergence": 0, "no_divergence_found": 0, "unverifiable": 0, "skipped": 0}
    for index, item in enumerate(results):
        status, verdict = _validate_result(item, index)
        if status == "skipped":
            counts["skipped"] += 1
        if verdict == Verdict.DIVERGENCE.value:
            counts["divergence"] += 1
        elif verdict == Verdict.NO_DIVERGENCE_FOUND.value:
            counts["no_divergence_found"] += 1
        elif verdict == Verdict.UNVERIFIABLE.value:
            counts["unverifiable"] += 1
    if total_values != counts:
        _fail("receipt.totals does not match the counts in receipt.results")
    _require_str(data, "started_at", "receipt", max_len=64)
    _require_number(data, "elapsed_s", "receipt", min_value=0)
    return data


def validate_receipt_dict(data: Any) -> dict[str, Any]:
    try:
        return _validate_receipt(data)
    except ReceiptValidationError:
        raise
    except (KeyError, TypeError, ValueError, RecursionError, OverflowError, IndexError, AttributeError) as exc:
        raise ReceiptValidationError(f"invalid receipt: {type(exc).__name__}") from None


def _reject_json_constant(token: str) -> NoReturn:
    _fail(f"invalid JSON constant: {token}")


def validate_receipt_json(text: str, *, max_bytes: int = 2_000_000) -> dict[str, Any]:
    if not isinstance(text, str):
        _fail("receipt JSON must be a string")
    if not _is_int(max_bytes) or max_bytes < 0:
        _fail("max_bytes must be a non-negative integer")
    try:
        raw = text.encode("utf-8")
    except UnicodeEncodeError:
        _fail("receipt JSON is not valid Unicode")
    if len(raw) > max_bytes:
        _fail(f"receipt JSON exceeds {max_bytes} bytes")
    try:
        parsed = json.loads(text, parse_constant=_reject_json_constant)
    except ReceiptValidationError:
        raise
    except (ValueError, TypeError, RecursionError) as exc:
        raise ReceiptValidationError(f"invalid receipt JSON: {type(exc).__name__}") from None
    return validate_receipt_dict(parsed)


def _observation_from_dict(obs: dict[str, Any]) -> Observation:
    return Observation(
        kind=obs["kind"],
        value_repr=obs["value_repr"],
        exc_type=obs["exc_type"],
        exc_msg=obs["exc_msg"],
        mutated_repr=obs["mutated_repr"],
        io_event=obs["io_event"],
    )


def _resources_from_dict(raw: dict[str, Any]) -> ResourceProfile:
    scaling = None
    if raw["scaling"] is not None:
        sc = raw["scaling"]
        scaling = ScalingProbe(
            param=sc["param"],
            sizes=tuple(sc["sizes"]),
            points=tuple(
                ScalingPoint(
                    size=point["size"],
                    old_peak_mem_bytes=point["old_peak_mem_bytes"],
                    new_peak_mem_bytes=point["new_peak_mem_bytes"],
                    old_cpu_us=float(point["old_cpu_us"]),
                    new_cpu_us=float(point["new_cpu_us"]),
                    old_opcodes=point.get("old_opcodes"),
                    new_opcodes=point.get("new_opcodes"),
                )
                for point in sc["points"]
            ),
            old_cpu_growth=sc["old_cpu_growth"],
            new_cpu_growth=sc["new_cpu_growth"],
            old_mem_growth=sc["old_mem_growth"],
            new_mem_growth=sc["new_mem_growth"],
            scaling_regression=sc["scaling_regression"],
            old_opcode_growth=sc.get("old_opcode_growth"),
            new_opcode_growth=sc.get("new_opcode_growth"),
            old_class=sc.get("old_class"),
            new_class=sc.get("new_class"),
            old_r_squared=sc.get("old_r_squared"),
            new_r_squared=sc.get("new_r_squared"),
            fit_metric=sc.get("fit_metric"),
        )
    return ResourceProfile(
        samples_profiled=raw["samples_profiled"],
        old_peak_mem_bytes=raw["old_peak_mem_bytes"],
        new_peak_mem_bytes=raw["new_peak_mem_bytes"],
        mem_ratio=raw["mem_ratio"],
        mem_regression=raw["mem_regression"],
        old_cpu_median_us=float(raw["old_cpu_median_us"]),
        new_cpu_median_us=float(raw["new_cpu_median_us"]),
        cpu_ratio=raw["cpu_ratio"],
        cpu_regression=raw["cpu_regression"],
        old_cpu_iqr_us=raw["old_cpu_iqr_us"],
        new_cpu_iqr_us=raw["new_cpu_iqr_us"],
        old_opcodes=raw.get("old_opcodes"),
        new_opcodes=raw.get("new_opcodes"),
        opcode_ratio=raw.get("opcode_ratio"),
        opcode_regression=raw.get("opcode_regression", False),
        scaling=scaling,
        note=raw["note"],
    )


def _result_from_dict(item: dict[str, Any]) -> FunctionResult:
    reason = Reason(item["reason"]) if item["reason"] is not None else None
    verdict = Verdict(item["verdict"]) if item["verdict"] is not None else None
    qualname = item["qualname"]
    if "." not in qualname:
        callable_kind = "function"
    elif reason == Reason.NEEDS_RECEIVER:
        callable_kind = "method"
    else:
        callable_kind = "staticmethod"
    pair = FunctionPair(
        id=item["id"],
        path=item["path"],
        old_path=item["old_path"],
        qualname=qualname,
        old_src=None,
        new_src=None,
        old_span=None,
        new_span=None,
        status=item["status"],
        signature_compat=None,
        callable_kind=callable_kind,
        complexity=0,
        queued_via=item["queued_via"],
    )
    coverage = None
    if item["coverage"] is not None:
        cov = item["coverage"]
        coverage = Coverage(
            old_branch_pct=cov["old_branch_pct"],
            new_branch_pct=cov["new_branch_pct"],
            old_unreached=tuple(
                UnreachedBranch(line=branch["line"], cond=branch["cond"]) for branch in cov["old_unreached"]
            ),
            tests_branch_pct=cov["tests_branch_pct"],
        )
    strategy = None
    if item["strategy"] is not None:
        raw_strategy = item["strategy"]
        strategy = Strategy(
            source=raw_strategy["source"],
            expr=raw_strategy["expr"],
            model=raw_strategy["model"],
            rounds=raw_strategy["rounds"],
            rejection_rate=raw_strategy["rejection_rate"],
            cache_key=raw_strategy["cache_key"],
        )
    divergence = None
    if item["divergence"] is not None:
        raw_div = item["divergence"]
        divergence = Divergence(
            args_repr=tuple(raw_div["args_repr"]),
            kwargs_repr=dict(raw_div["kwargs_repr"]),
            args_encoded=raw_div["args_encoded"],
            field=raw_div["field"],
            old=_observation_from_dict(raw_div["old"]),
            new=_observation_from_dict(raw_div["new"]),
            shrunk=raw_div["shrunk"],
        )
    flags = tuple(
        PurityFlag(code=Reason(flag["code"]), side=flag["side"], line=flag["line"], detail=flag["detail"])
        for flag in item["purity_flags"]
    )
    purity = PurityReport(static_flags=flags, pure=not flags)
    raw_resources = item.get("resources")
    resources = _resources_from_dict(raw_resources) if raw_resources is not None else None
    return FunctionResult(
        pair=pair,
        verdict=verdict,
        reason=reason,
        detail=item["detail"],
        inputs_run=item["inputs_run"],
        inputs_rejected=item["inputs_rejected"],
        inconclusive=item["inconclusive"],
        coverage=coverage,
        strategy=strategy,
        divergence=divergence,
        purity=purity,
        resources=resources,
        repro=item["repro"],
        elapsed_s=item["elapsed_s"],
    )


def receipt_from_dict(data: dict[str, Any]) -> Receipt:
    validated = validate_receipt_dict(data)
    config = validated["config"]
    return Receipt(
        repo=validated["repo"],
        base_sha=validated["base_sha"],
        head_sha=validated["head_sha"],
        seed=validated["seed"],
        config=Config(
            max_examples=config["max_examples"],
            time_budget_s=config["time_budget_s"],
            timeout_s=config["timeout_s"],
            float_tol=config["float_tol"],
            compare_messages=config["compare_messages"],
        ),
        results=tuple(_result_from_dict(item) for item in validated["results"]),
        started_at=validated["started_at"],
        elapsed_s=validated["elapsed_s"],
        schema=validated["schema"],
        tool_version=validated["tool_version"],
    )


# ------------------------------------------------------------------ snippet text


def _is_name(text: object) -> bool:
    return isinstance(text, str) and text.isidentifier() and not keyword.iskeyword(text)


def _is_dotted_name(text: object) -> bool:
    return isinstance(text, str) and all(_is_name(part) for part in text.split("."))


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


_SAFE_EXPR_MAX_CHARS = 4096
_SAFE_EXPR_MAX_DEPTH = 64


class _UnsafeExpr(Exception):
    pass


_BUILTIN_CONSTRUCTORS: dict[str, Any] = {
    "float": float,
    "complex": complex,
    "bytearray": bytearray,
    "range": range,
    "slice": slice,
    "set": set,
    "frozenset": frozenset,
}

_NAMED_CONSTRUCTORS: dict[str, tuple[Any, str]] = {
    "Decimal": (Decimal, "from decimal import Decimal"),
    "Fraction": (Fraction, "from fractions import Fraction"),
    "UUID": (uuid.UUID, "from uuid import UUID"),
    "IPv4Address": (ipaddress.IPv4Address, "from ipaddress import IPv4Address"),
    "IPv6Address": (ipaddress.IPv6Address, "from ipaddress import IPv6Address"),
    "IPv4Network": (ipaddress.IPv4Network, "from ipaddress import IPv4Network"),
    "IPv6Network": (ipaddress.IPv6Network, "from ipaddress import IPv6Network"),
    "IPv4Interface": (ipaddress.IPv4Interface, "from ipaddress import IPv4Interface"),
    "IPv6Interface": (ipaddress.IPv6Interface, "from ipaddress import IPv6Interface"),
    "PurePosixPath": (pathlib.PurePosixPath, "from pathlib import PurePosixPath"),
    "PureWindowsPath": (pathlib.PureWindowsPath, "from pathlib import PureWindowsPath"),
}

_DATETIME_CONSTRUCTORS = ("date", "time", "datetime", "timedelta", "timezone")


def _dotted_parts(node: ast.AST) -> list[str] | None:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    parts.append(current.id)
    parts.reverse()
    return parts


def _eval_safe_call(node: ast.Call, imports: set[str], depth: int) -> Any:
    func = node.func
    constructor: Any
    if isinstance(func, ast.Name):
        if func.id in _BUILTIN_CONSTRUCTORS:
            constructor = _BUILTIN_CONSTRUCTORS[func.id]
        elif func.id in _NAMED_CONSTRUCTORS:
            constructor, import_line = _NAMED_CONSTRUCTORS[func.id]
            imports.add(import_line)
        else:
            raise _UnsafeExpr()
    elif isinstance(func, ast.Attribute):
        parts = _dotted_parts(func)
        if parts == ["re", "compile"]:
            constructor = re.compile
            imports.add("import re")
        elif (
            parts is not None
            and len(parts) == 2
            and parts[0] == "datetime"
            and parts[1] in _DATETIME_CONSTRUCTORS
        ):
            constructor = getattr(datetime, parts[1])
            imports.add("import datetime")
        else:
            raise _UnsafeExpr()
    else:
        raise _UnsafeExpr()
    args = [_eval_safe_node(arg, imports, depth + 1) for arg in node.args]
    kwargs: dict[str, Any] = {}
    for keyword in node.keywords:
        if keyword.arg is None:
            raise _UnsafeExpr()
        kwargs[keyword.arg] = _eval_safe_node(keyword.value, imports, depth + 1)
    try:
        return constructor(*args, **kwargs)
    except Exception:
        raise _UnsafeExpr()


def _eval_safe_node(node: ast.AST, imports: set[str], depth: int) -> Any:
    if depth > _SAFE_EXPR_MAX_DEPTH:
        raise _UnsafeExpr()
    if isinstance(node, ast.Constant):
        value = node.value
        if value is None or isinstance(value, (bool, int, float, complex, str, bytes)):
            return value
        raise _UnsafeExpr()
    if isinstance(node, ast.List):
        return [_eval_safe_node(item, imports, depth + 1) for item in node.elts]
    if isinstance(node, ast.Tuple):
        return tuple(_eval_safe_node(item, imports, depth + 1) for item in node.elts)
    if isinstance(node, ast.Set):
        return {_eval_safe_node(item, imports, depth + 1) for item in node.elts}
    if isinstance(node, ast.Dict):
        result: dict[Any, Any] = {}
        for key_node, value_node in zip(node.keys, node.values):
            if key_node is None:
                raise _UnsafeExpr()
            result[_eval_safe_node(key_node, imports, depth + 1)] = _eval_safe_node(
                value_node, imports, depth + 1
            )
        return result
    if isinstance(node, ast.UnaryOp) and isinstance(node.operand, ast.Constant):
        operand = node.operand.value
        if isinstance(operand, (int, float, complex)) and not isinstance(operand, bool):
            if isinstance(node.op, ast.USub):
                return -operand
            if isinstance(node.op, ast.UAdd):
                return +operand
        raise _UnsafeExpr()
    if isinstance(node, ast.Attribute):
        parts = _dotted_parts(node)
        if parts == ["datetime", "timezone", "utc"]:
            imports.add("import datetime")
            return datetime.timezone.utc
        raise _UnsafeExpr()
    if isinstance(node, ast.Call):
        return _eval_safe_call(node, imports, depth)
    raise _UnsafeExpr()


def _eval_safe_expr(text: str | None) -> tuple[Any, set[str]] | None:
    if text is None:
        return None
    stripped = text.strip()
    if not stripped or len(stripped) > _SAFE_EXPR_MAX_CHARS:
        return None
    try:
        tree = ast.parse(stripped, mode="eval")
    except _LITERAL_ERRORS:
        return None
    imports: set[str] = set()
    try:
        value = _eval_safe_node(tree.body, imports, 0)
    except _UnsafeExpr:
        return None
    except Exception:
        return None
    return value, imports


def _analyze_safe_expr(text: str | None) -> set[str] | None:
    evaluated = _eval_safe_expr(text)
    return None if evaluated is None else evaluated[1]


def _callable_target(result: FunctionResult) -> tuple[str, str, str] | None:
    """(import name, call target, test-name stem) for a function or staticmethod."""
    pair = result.pair
    qualname = pair.qualname
    if pair.callable_kind == "function":
        if not _is_name(qualname):
            return None
        return qualname, qualname, qualname
    if pair.callable_kind == "staticmethod":
        parts = qualname.split(".")
        if len(parts) != 2:
            return None
        cls, method = parts
        if not (_is_name(cls) and _is_name(method)):
            return None
        return cls, f"{cls}.{method}", method
    return None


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


def _rebuild_call(encoded: Any) -> tuple[tuple[str, ...], dict[str, str], set[str]] | None:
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
    imports: set[str] = set()
    for text in (*args, *kwargs.values()):
        analyzed = _analyze_safe_expr(text)
        if analyzed is None:
            return None
        imports.update(analyzed)
    return args, kwargs, imports


def _valid_call(div: Divergence) -> tuple[tuple[str, ...], dict[str, str], set[str]] | None:
    args = tuple(div.args_repr)
    kwargs = dict(div.kwargs_repr)
    imports: set[str] = set()
    if all(_is_name(key) for key in kwargs):
        ok = True
        for text in (*args, *kwargs.values()):
            analyzed = _analyze_safe_expr(text)
            if analyzed is None:
                ok = False
                break
            imports.update(analyzed)
        if ok:
            return args, kwargs, imports
    return _rebuild_call(div.args_encoded)


def _call_args(args: tuple[str, ...], kwargs: dict[str, str], *, spread: bool) -> str:
    parts = [_render(arg, spread) for arg in args]
    parts.extend(f"{key}={_render(value, spread)}" for key, value in sorted(kwargs.items()))
    return ", ".join(parts)


def _exc_spec(exc_type: str | None, imported_name: str) -> tuple[str, str | None] | None:
    """(exception name, import line or None) for an exception reference; None when it cannot be imported."""
    if not exc_type or "." not in exc_type:
        return None
    module, name = exc_type.rsplit(".", 1)
    if not _is_dotted_name(module) or not _is_name(name) or name == imported_name:
        return None
    if module == "builtins":
        return name, None
    return name, f"from {module} import {name}"


def _type_name(value: Any) -> str | None:
    cls = type(value)
    if getattr(cls, "__module__", None) != "builtins" or not _is_name(cls.__name__):
        return None
    return cls.__name__


_TYPE_ASSERTS: dict[type, tuple[str, str]] = {
    Decimal: ("Decimal", "from decimal import Decimal"),
    Fraction: ("Fraction", "from fractions import Fraction"),
    uuid.UUID: ("UUID", "from uuid import UUID"),
    ipaddress.IPv4Address: ("IPv4Address", "from ipaddress import IPv4Address"),
    ipaddress.IPv6Address: ("IPv6Address", "from ipaddress import IPv6Address"),
    ipaddress.IPv4Network: ("IPv4Network", "from ipaddress import IPv4Network"),
    ipaddress.IPv6Network: ("IPv6Network", "from ipaddress import IPv6Network"),
    ipaddress.IPv4Interface: ("IPv4Interface", "from ipaddress import IPv4Interface"),
    ipaddress.IPv6Interface: ("IPv6Interface", "from ipaddress import IPv6Interface"),
    pathlib.PurePosixPath: ("PurePosixPath", "from pathlib import PurePosixPath"),
    pathlib.PureWindowsPath: ("PureWindowsPath", "from pathlib import PureWindowsPath"),
    datetime.date: ("datetime.date", "import datetime"),
    datetime.time: ("datetime.time", "import datetime"),
    datetime.datetime: ("datetime.datetime", "import datetime"),
    datetime.timedelta: ("datetime.timedelta", "import datetime"),
    datetime.timezone: ("datetime.timezone", "import datetime"),
    re.Pattern: ("re.Pattern", "import re"),
}


def _type_assert_info(value: Any) -> tuple[str, str] | None:
    info = _TYPE_ASSERTS.get(type(value))
    if info is not None:
        return info
    name = _type_name(value)
    if name is None:
        return None
    return name, ""


def _has_nan(value: Any, depth: int = 0) -> bool:
    if depth > 32:
        return True
    if isinstance(value, float):
        return math.isnan(value)
    if isinstance(value, Decimal):
        return value.is_nan()
    if isinstance(value, complex):
        return math.isnan(value.real) or math.isnan(value.imag)
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_has_nan(item, depth + 1) for item in value)
    if isinstance(value, dict):
        return any(
            _has_nan(key, depth + 1) or _has_nan(item, depth + 1) for key, item in value.items()
        )
    return False


def _distinguish(old_value: Any, new_repr: str | None) -> tuple[tuple[str, ...], set[str]] | None:
    """Extra assertions for values Python compares equal: 1 vs 1.0, True vs 1, 0.0 vs -0.0, -0 vs 0.

    Returns (lines, import lines) or None when no Python assertion tells the two apart.
    """
    evaluated = _eval_safe_expr(new_repr)
    if evaluated is None:
        return (), set()
    new_value = evaluated[0]
    try:
        equal = bool(old_value == new_value)
    except Exception:
        return None
    if not equal:
        return (), set()
    if type(old_value) is not type(new_value):
        info = _type_assert_info(old_value)
        if info is None:
            return None
        name, import_line = info
        return (f"    assert type(_seam_result) is {name}",), ({import_line} if import_line else set())
    if isinstance(old_value, float) and math.copysign(1.0, old_value) != math.copysign(1.0, new_value):
        sign = "-1.0" if math.copysign(1.0, old_value) < 0 else "1.0"
        return (f"    assert math.copysign(1, _seam_result) == {sign}",), {"import math"}
    if (
        isinstance(old_value, Decimal)
        and isinstance(new_value, Decimal)
        and old_value == 0
        and new_value == 0
        and old_value.is_signed() != new_value.is_signed()
    ):
        marker = "" if old_value.is_signed() else "not "
        return (f"    assert {marker}_seam_result.is_signed()",), set()
    return None


def _post_state(text: str | None) -> tuple[list[Any], dict[Any, Any]] | None:
    if text is None:
        return None
    evaluated = _eval_safe_expr(text)
    if evaluated is None:
        return None
    value = evaluated[0]
    if not isinstance(value, tuple) or len(value) != 2:
        return None
    post_args, post_kwargs = value
    if not isinstance(post_args, (tuple, list)) or not isinstance(post_kwargs, dict):
        return None
    return list(post_args), post_kwargs


def _import_symbol(line: str) -> str:
    if line.startswith("import "):
        return line[len("import ") :].strip()
    if line.startswith("from ") and " import " in line:
        return line.rsplit(" import ", 1)[1].strip()
    return line


def _finish_snippet(
    imports: set[str],
    module: str,
    imported_name: str,
    test_stem: str,
    body: list[str],
) -> str | None:
    for line in imports:
        if _import_symbol(line) == imported_name:
            return None
    plain = sorted(line for line in imports if line.startswith("import "))
    froms = sorted(line for line in imports if line.startswith("from "))
    header = "\n".join([*plain, *froms, f"from {module} import {imported_name}"])
    return f"{header}\n\n\ndef test_{test_stem}_keeps_old_behavior():\n" + "\n".join(body)


def _return_snippet(
    test_stem: str,
    imported_name: str,
    module: str,
    call: str,
    div: Divergence,
    call_imports: set[str],
    *,
    spread: bool,
) -> str | None:
    old_text = div.old.value_repr
    if old_text is None:
        return None
    imports = set(call_imports)
    if _is_nan_repr(old_text):
        imports.add("import math")
        body = [f"    _seam_result = {call}", "    assert math.isnan(_seam_result)"]
        return _finish_snippet(imports, module, imported_name, test_stem, body)
    evaluated = _eval_safe_expr(old_text)
    if evaluated is None:
        return None
    old_value, old_imports = evaluated
    if isinstance(old_value, Decimal) and old_value.is_nan():
        imports.update(old_imports)
        if old_value.is_snan():
            check = "isinstance(_seam_result, Decimal) and _seam_result.is_snan()"
        else:
            check = "isinstance(_seam_result, Decimal) and _seam_result.is_nan()"
        body = [f"    _seam_result = {call}", f"    assert {check}"]
        return _finish_snippet(imports, module, imported_name, test_stem, body)
    if _has_nan(old_value):
        return None
    extra = _distinguish(old_value, div.new.value_repr)
    if extra is None:
        return None
    extra_lines, extra_imports = extra
    imports.update(old_imports)
    imports.update(extra_imports)
    body = [f"    _seam_result = {call}", f"    assert _seam_result == {_render(old_text, spread)}"]
    body.extend(extra_lines)
    return _finish_snippet(imports, module, imported_name, test_stem, body)


def _raise_snippet(
    test_stem: str,
    imported_name: str,
    module: str,
    call: str,
    div: Divergence,
    call_imports: set[str],
    *,
    with_message: bool,
) -> str | None:
    spec = _exc_spec(div.old.exc_type, imported_name)
    if spec is None:
        return None
    name, import_line = spec
    imports = set(call_imports)
    imports.add("import pytest")
    if import_line is not None:
        imports.add(import_line)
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
    return _finish_snippet(imports, module, imported_name, test_stem, body)


def _mutation_snippet(
    test_stem: str,
    imported_name: str,
    call_target: str,
    module: str,
    args: tuple[str, ...],
    kwargs: dict[str, str],
    div: Divergence,
    call_imports: set[str],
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
    imports = set(call_imports)
    setup: list[str] = []
    call_parts: list[str] = []
    asserts: list[str] = []
    for index, text in enumerate(args):
        post_repr = canon_repr(post_args[index])
        post_imports = _analyze_safe_expr(post_repr)
        if post_imports is None:
            return None
        imports.update(post_imports)
        local = f"arg{index}"
        setup.append(f"    {local} = {_render(text, spread)}")
        call_parts.append(local)
        asserts.append(f"    assert {local} == {_render(post_repr, spread)}")
    for key in sorted(kwargs):
        if key not in post_kwargs:
            return None
        post_repr = canon_repr(post_kwargs[key])
        post_imports = _analyze_safe_expr(post_repr)
        if post_imports is None:
            return None
        imports.update(post_imports)
        local = f"kw_{key}"
        setup.append(f"    {local} = {_render(kwargs[key], spread)}")
        call_parts.append(f"{key}={local}")
        asserts.append(f"    assert {local} == {_render(post_repr, spread)}")
    if not setup:
        return None
    body = setup + [f"    {call_target}({', '.join(call_parts)})"] + asserts
    return _finish_snippet(imports, module, imported_name, test_stem, body)


def _build_snippet(result: FunctionResult, *, spread: bool) -> str | None:
    if result.verdict != Verdict.DIVERGENCE or result.divergence is None:
        return None
    target = _callable_target(result)
    if target is None:
        return None
    imported_name, call_target, test_stem = target
    div = result.divergence
    module = module_name(result.pair.path)
    if not _is_dotted_name(module):
        return None
    call_args = _valid_call(div)
    if call_args is None:
        return None
    args, kwargs, call_imports = call_args
    call = f"{call_target}({_call_args(args, kwargs, spread=spread)})"
    if div.field == "mutation":
        snippet = _mutation_snippet(
            test_stem, imported_name, call_target, module, args, kwargs, div, call_imports, spread=spread
        )
    elif div.old.kind == "raise":
        snippet = _raise_snippet(
            test_stem,
            imported_name,
            module,
            call,
            div,
            call_imports,
            with_message=div.field == "message",
        )
    elif div.old.kind == "return":
        snippet = _return_snippet(
            test_stem, imported_name, module, call, div, call_imports, spread=spread
        )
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


_WWW_RE = re.compile(r"(?i)www\.")


def _plain(text: object) -> str:
    """Free text for an HTML/Markdown position: one line, HTML-escaped, no links or images."""
    escaped = html.escape(str(text).replace("\r", " ").replace("\n", " "), quote=False)
    escaped = escaped.replace("[", "&#91;").replace("]", "&#93;")
    escaped = escaped.replace("://", "&#58;//")
    escaped = escaped.replace("@", "&#64;")
    return _WWW_RE.sub("www&#46;", escaped)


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


def _fmt_scaled(value: float, unit: str) -> str:
    text = f"{value:.1f}".rstrip("0").rstrip(".")
    return f"{text} {unit}"


def _fmt_bytes(value: int) -> str:
    size = int(value)
    for unit, scale in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if size >= scale:
            return _fmt_scaled(size / scale, unit)
    return f"{size} B"


def _fmt_us(value: float) -> str:
    us = round(float(value), 1)
    if us >= 1_000_000:
        return _fmt_scaled(us / 1_000_000, "s")
    if us >= 1_000:
        return _fmt_scaled(us / 1_000, "ms")
    return _fmt_scaled(us, "us")


def _fmt_ratio(value: float | None) -> str:
    if value is None:
        return "—"
    text = f"{round(float(value), 2):.2f}".rstrip("0").rstrip(".")
    return f"{text}x"


def _verdict_label(result: FunctionResult) -> str:
    if result.verdict == Verdict.DIVERGENCE:
        return "🔴 DIVERGENCE"
    if result.verdict == Verdict.NO_DIVERGENCE_FOUND:
        label = "🟢 NO DIVERGENCE FOUND"
        res = result.resources
        if res is not None and res.has_regression:
            label += " (⚠️ resource)"
        return label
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
        notes.append(_plain(_cut(label, MAX_VALUE_CHARS)))
    if strategy.rounds:
        notes.append(f"{strategy.rounds} round" + ("" if strategy.rounds == 1 else "s"))
    suffix = f" ({', '.join(notes)})" if notes else ""
    return f"Strategy: {_inline(_cut(strategy.expr))}{suffix}"


def _resource_advisory(res: ResourceProfile) -> str:
    tripped: list[str] = []
    if res.mem_regression:
        tripped.append("peak memory")
    if res.cpu_regression:
        tripped.append("CPU time")
    if res.opcode_regression:
        tripped.append("deterministic opcodes")
    if res.scaling is not None and res.scaling.scaling_regression:
        tripped.append("empirical scaling")
    if len(tripped) == 1:
        joined = tripped[0]
    else:
        joined = ", ".join(tripped[:-1]) + " and " + tripped[-1]
    return (
        f"⚠️ **Resource regression advisory:** {_plain(joined)} regressed relative to base; "
        "the behavioral verdict is unchanged."
    )


def _fmt_class(value: str | None) -> str:
    return value if value is not None else "—"


def _fmt_r2(value: float | None) -> str:
    return "—" if value is None else f"{round(float(value), 4):.3f}"


def _scaling_line(scaling: ScalingProbe) -> str:
    sizes = ", ".join(str(size) for size in scaling.sizes)
    parts = [
        f"CPU growth {_fmt_ratio(scaling.old_cpu_growth)} → {_fmt_ratio(scaling.new_cpu_growth)}",
        f"memory growth {_fmt_ratio(scaling.old_mem_growth)} → {_fmt_ratio(scaling.new_mem_growth)}",
    ]
    if scaling.old_opcode_growth is not None or scaling.new_opcode_growth is not None:
        parts.append(
            f"opcode growth {_fmt_ratio(scaling.old_opcode_growth)} → "
            f"{_fmt_ratio(scaling.new_opcode_growth)}"
        )
    line = f"Empirical scaling ({_plain(_cut(scaling.param))}, {sizes}): {'; '.join(parts)}"
    if scaling.old_class is not None or scaling.new_class is not None:
        metric = scaling.fit_metric if scaling.fit_metric is not None else "cpu_us"
        old_r2 = _fmt_r2(scaling.old_r_squared)
        new_r2 = _fmt_r2(scaling.new_r_squared)
        r2_text = f"R^2={old_r2}" if old_r2 == new_r2 else f"R^2={old_r2}→{new_r2}"
        line += (
            f" · class {_fmt_class(scaling.old_class)} → {_fmt_class(scaling.new_class)}"
            f" ({metric}, {r2_text})"
        )
    return line


def _resource_lines(res: ResourceProfile) -> list[str]:
    lines = [
        f"Peak memory: {_fmt_bytes(res.old_peak_mem_bytes)} → {_fmt_bytes(res.new_peak_mem_bytes)}"
        f" ({_fmt_ratio(res.mem_ratio)})",
        f"Median CPU: {_fmt_us(res.old_cpu_median_us)} → {_fmt_us(res.new_cpu_median_us)}"
        f" ({_fmt_ratio(res.cpu_ratio)})",
    ]
    if res.old_opcodes is not None and res.new_opcodes is not None:
        ratio = res.opcode_ratio
        if ratio is None and res.old_opcodes > 0:
            ratio = res.new_opcodes / res.old_opcodes
        lines.append(
            f"Deterministic opcodes: {res.old_opcodes:,} → {res.new_opcodes:,} ({_fmt_ratio(ratio)})"
        )
    scaling = res.scaling
    if scaling is not None and scaling.points:
        lines.append(_scaling_line(scaling))
    if res.note:
        lines.append(f"Note: {_plain(_cut(res.note))}")
    return lines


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
        res = result.resources
        resource_flag = res is not None and res.has_regression
        shown_pct = None
        if result.coverage is not None:
            shown_pct = result.coverage.old_branch_pct
            if shown_pct is None:
                shown_pct = result.coverage.new_branch_pct
        summary = f"{result.inputs_run} inputs"
        if shown_pct is not None:
            summary += f", {_fmt_pct(shown_pct)} branches"
        if resource_flag:
            summary += " (⚠️ resource)"
        tag = "<details open>" if resource_flag else "<details>"
        lines = [f"{tag}<summary>🟢 <code>{qual}</code>: {summary}</summary>", ""]
        lines.append(
            f"Inputs: {result.inputs_run} run, {result.inputs_rejected} rejected, {result.inconclusive} inconclusive"
        )
        if res is not None:
            if resource_flag:
                lines.append(_resource_advisory(res))
            lines.extend(_resource_lines(res))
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


_URL_FORBIDDEN = frozenset('<>()[]"\'`')


def _validate_artifact_url(url: str) -> str:
    if not isinstance(url, str):
        raise ValueError("artifact_url must be a string")
    if len(url) > 2048:
        raise ValueError("artifact_url is too long")
    if not url.startswith("https://"):
        raise ValueError("artifact_url must start with https://")
    for char in url:
        code = ord(char)
        if char.isspace() or code < 0x20 or 0x7F <= code <= 0x9F or char in _URL_FORBIDDEN:
            raise ValueError("artifact_url contains a disallowed character")
    return url


def to_markdown(receipt: Receipt, *, artifact_url: str | None = None) -> str:
    if artifact_url is not None:
        artifact_url = _validate_artifact_url(artifact_url)
    ordered = sorted(receipt.results, key=_sort_key)
    head_lines = [
        MARKER,
        f"## Behavior Receipt · `{receipt.base_sha[:7]}` → `{receipt.head_sha[:7]}`",
        "",
        _totals_line(receipt),
        "",
        "| Function | Verdict | Inputs | Branch cov (old→new) |",
        "|---|---|---|---|",
    ]
    rows = [_table_row(r) for r in ordered]
    blocks = [_details_block(r) for r in ordered] if len(ordered) <= MAX_DETAIL_RESULTS else []
    footer = f"Seed {receipt.seed} · seam {_plain(receipt.tool_version)}"
    if artifact_url is not None:
        footer += f" · [receipt.json]({artifact_url})"
    tail_lines = ["---", DISCLAIMER, footer]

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

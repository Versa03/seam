"""Deterministic differential resource profiling and empirical scaling probes.

See docs/CONTRACTS.md section 15.2. This module depends only on the standard library,
seam_diff.model, and seam_diff.codec. Worker profiling is duck-typed through
getattr(worker, "profile", None) so legacy workers without the profile op are handled
cleanly.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import math
import time
from typing import Any, Callable, NamedTuple, Sequence

from seam_diff import codec
from seam_diff.model import (
    Config,
    FunctionPair,
    ResourceProfile,
    ScalingPoint,
    ScalingProbe,
    module_name,
)

_MAX_DEPTH = 16
_MAX_NODES = 5000
_MAX_SCALING_MEM = 50_000_000
_MAX_SCALING_OPCODES = 1_000_000
_REPEATS = 3
COLLECTION_SIZES = (32, 64, 128, 256, 512, 1024)
INT_SIZES = (16, 32, 64, 128, 256)
_COLLECTION_TYPES = (list, tuple, dict, set, frozenset, str, bytes)
_COMPLEXITY_BASES: tuple[tuple[str, Callable[[float], float]], ...] = (
    ("O(log n)", lambda n: math.log2(n)),
    ("O(n)", lambda n: n),
    ("O(n log n)", lambda n: n * math.log2(n)),
    ("O(n^2)", lambda n: n * n),
    ("O(n^3+)", lambda n: n * n * n),
)


def _size(value: Any, depth: int, counter: list[int]) -> int:
    if counter[0] >= _MAX_NODES:
        return 0
    counter[0] += 1
    if isinstance(value, (str, bytes, bytearray)):
        return len(value)
    if isinstance(value, (list, tuple, set, frozenset)):
        if depth >= _MAX_DEPTH:
            return 1
        total = 1
        for item in value:
            if counter[0] >= _MAX_NODES:
                break
            total += _size(item, depth + 1, counter)
        return total
    if isinstance(value, dict):
        if depth >= _MAX_DEPTH:
            return 1
        total = 1
        for key, val in value.items():
            if counter[0] >= _MAX_NODES:
                break
            total += _size(key, depth + 1, counter) + _size(val, depth + 1, counter)
        return total
    if isinstance(value, int) and not isinstance(value, bool):
        return max(1, value.bit_length())
    return 1


def input_size(args: tuple, kwargs: dict) -> int:
    counter = [0]
    return _size(args, 0, counter) + _size(kwargs, 0, counter)


def canonical_key(args: tuple, kwargs: dict) -> tuple:
    return (
        tuple(codec.canon_repr(a) for a in args),
        tuple(sorted((k, codec.canon_repr(v)) for k, v in kwargs.items())),
    )


class TopKSampler:
    def __init__(self, k: int = 5) -> None:
        self.k = max(0, int(k))
        self._entries: list[tuple[tuple, int, tuple, tuple, dict]] = []
        self._keys: set[tuple] = set()

    def add(self, args: tuple, kwargs: dict) -> None:
        if self.k <= 0:
            return
        key = canonical_key(args, kwargs)
        if key in self._keys:
            return
        size = input_size(args, kwargs)
        rank = (-size, key)
        if len(self._entries) >= self.k and rank >= self._entries[-1][0]:
            return
        try:
            stored_args = copy.deepcopy(args)
            stored_kwargs = copy.deepcopy(kwargs)
        except Exception:
            return
        entry = (rank, size, key, stored_args, stored_kwargs)
        idx = 0
        while idx < len(self._entries) and self._entries[idx][0] <= rank:
            idx += 1
        self._entries.insert(idx, entry)
        self._keys.add(key)
        if len(self._entries) > self.k:
            removed = self._entries.pop()
            self._keys.discard(removed[2])

    def samples(self) -> list[tuple[tuple, dict]]:
        return [(entry[3], entry[4]) for entry in self._entries]


def _parse_signature(old_src: str, qualname: str) -> tuple[list[str], list[str]]:
    try:
        tree = ast.parse(old_src)
    except (SyntaxError, ValueError):
        return [], []
    target = qualname.split(".")[-1]
    func: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == target:
                func = node
                break
            if func is None:
                func = node
    if func is None:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name == target:
                    func = node
                    break
                if func is None:
                    func = node
    if func is None:
        return [], []
    args = func.args
    positional = [a.arg for a in list(args.posonlyargs) + list(args.args)]
    keyword_only = [a.arg for a in args.kwonlyargs]
    return positional, keyword_only


def _signature_names(pair: FunctionPair) -> tuple[list[str], list[str]]:
    if not pair.old_src:
        return [], []
    return _parse_signature(pair.old_src, pair.qualname)


def parameter_names(pair: FunctionPair) -> list[str]:
    positional, keyword_only = _signature_names(pair)
    return positional + keyword_only


def _named_values(pair: FunctionPair, args: tuple, kwargs: dict) -> list[tuple[str, Any]]:
    positional, keyword_only = _signature_names(pair)
    named: dict[str, Any] = {}
    order: list[str] = []
    for i, value in enumerate(args):
        name = positional[i] if i < len(positional) else f"arg{i}"
        if name not in named:
            order.append(name)
        named[name] = value
    for name in positional[len(args):] + keyword_only:
        if name in kwargs and name not in named:
            order.append(name)
            named[name] = kwargs[name]
    known = set(positional) | set(keyword_only)
    for key in sorted(kwargs):
        if key not in known and key not in named:
            order.append(key)
            named[key] = kwargs[key]
    return [(name, named[name]) for name in order]


def _representative_sample(samples: list[tuple[tuple, dict]]) -> tuple[tuple, dict] | None:
    if not samples:
        return None
    for args, kwargs in samples:
        if args or kwargs:
            return args, kwargs
    return samples[0]


def select_scalable_param(
    pair: FunctionPair,
    samples: list[tuple[tuple, dict]],
) -> tuple[str, Any, tuple[int, ...]] | None:
    rep = _representative_sample(samples)
    if rep is None:
        return None
    rep_args, rep_kwargs = rep
    named = _named_values(pair, rep_args, rep_kwargs)
    best: tuple[str, Any, int] | None = None
    for name, value in named:
        if isinstance(value, _COLLECTION_TYPES):
            length = len(value)
            if best is None or length > best[2]:
                best = (name, value, length)
    if best is not None:
        return best[0], best[1], COLLECTION_SIZES
    for name, value in named:
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return name, value, INT_SIZES
    return None


def _replace_param(
    pair: FunctionPair,
    args: tuple,
    kwargs: dict,
    name: str,
    value: Any,
) -> tuple[tuple, dict] | None:
    if name in kwargs:
        new_kwargs = dict(kwargs)
        new_kwargs[name] = value
        return tuple(args), new_kwargs
    positional, _ = _signature_names(pair)
    if name in positional:
        idx = positional.index(name)
        if idx < len(args):
            new_args = list(args)
            new_args[idx] = value
            return tuple(new_args), dict(kwargs)
        return None
    if name.startswith("arg") and name[3:].isdigit():
        idx = int(name[3:])
        if idx < len(args):
            new_args = list(args)
            new_args[idx] = value
            return tuple(new_args), dict(kwargs)
    return None


def _sequence_values(sample_val: Any, target_size: int, distinct: bool) -> list[Any]:
    if isinstance(sample_val, (set, frozenset)):
        observed = sorted(sample_val, key=codec.canon_repr)
    else:
        observed = list(sample_val)
    if distinct:
        if all(isinstance(e, int) and not isinstance(e, bool) for e in observed):
            base = min(observed) if observed else 0
            return [base + i for i in range(target_size)]
        if observed and all(isinstance(e, str) for e in observed):
            first_nonempty = next((s for s in observed if s), "")
            prefix = first_nonempty[:8] if first_nonempty else "item"
            return [f"{prefix}_{i}" for i in range(target_size)]
        if observed and all(isinstance(e, float) for e in observed):
            return [float(i) for i in range(target_size)]
        if not observed:
            return [i for i in range(target_size)]
        return [copy.deepcopy(observed[i % len(observed)]) for i in range(target_size)]
    if not observed:
        return [i for i in range(target_size)]
    return [copy.deepcopy(observed[i % len(observed)]) for i in range(target_size)]


def _scale_dict(sample_val: dict, target_size: int) -> dict | None:
    keys = list(sample_val.keys())
    if not keys:
        new_keys: list[Any] = [f"k_{i}" for i in range(target_size)]
    elif all(isinstance(k, str) for k in keys):
        new_keys = [f"k_{i}" for i in range(target_size)]
    elif all(isinstance(k, int) and not isinstance(k, bool) for k in keys):
        base = min(keys)
        new_keys = [base + i for i in range(target_size)]
    else:
        return None
    vals = list(sample_val.values())
    if not vals:
        return {k: 0 for k in new_keys}
    return {k: copy.deepcopy(vals[i % len(vals)]) for i, k in enumerate(new_keys)}


def scale_value(sample_val: Any, target_size: int, *, distinct: bool = True) -> Any:
    if isinstance(sample_val, bool):
        return sample_val
    if isinstance(sample_val, (list, tuple)):
        values = _sequence_values(sample_val, target_size, distinct)
        return tuple(values) if isinstance(sample_val, tuple) else values
    if isinstance(sample_val, (set, frozenset)):
        values = _sequence_values(sample_val, target_size, distinct)
        return frozenset(values) if isinstance(sample_val, frozenset) else set(values)
    if isinstance(sample_val, dict):
        return _scale_dict(sample_val, target_size)
    if isinstance(sample_val, str):
        if sample_val:
            return (sample_val * ((target_size // len(sample_val)) + 1))[:target_size]
        return "a" * target_size
    if isinstance(sample_val, bytes):
        if sample_val:
            return (sample_val * ((target_size // len(sample_val)) + 1))[:target_size]
        return b"a" * target_size
    if isinstance(sample_val, int):
        return target_size
    return sample_val


class _Measured(NamedTuple):
    old_peak: int
    new_peak: int
    old_cpu: float
    new_cpu: float
    old_iqr: float
    new_iqr: float
    old_opcodes: int | None = None
    new_opcodes: int | None = None


def _opcodes_of(stats: Any) -> int | None:
    try:
        value = getattr(stats, "opcodes", None)
    except Exception:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0:
        return None
    return value


def fit_complexity_class(
    sizes: Sequence[int],
    values: Sequence[float],
) -> tuple[str, float] | None:
    if len(sizes) < 3 or len(sizes) != len(values):
        return None
    xs = [float(s) for s in sizes]
    ys = [float(v) for v in values]
    if any(not math.isfinite(x) or x <= 0.0 for x in xs):
        return None
    if any(not math.isfinite(y) or y < 0.0 for y in ys):
        return None
    mean_y = sum(ys) / len(ys)
    if max(ys) - min(ys) <= max(5.0, 0.05 * mean_y):
        return ("O(1)", 1.0)
    ss_tot = sum((y - mean_y) ** 2 for y in ys)
    if ss_tot <= 0.0:
        return ("O(1)", 1.0)
    scores: list[tuple[str, float]] = []
    for name, basis in _COMPLEXITY_BASES:
        fs = [basis(x) for x in xs]
        mean_f = sum(fs) / len(fs)
        sxx = sum((f - mean_f) ** 2 for f in fs)
        if sxx <= 0.0:
            continue
        sxy = sum((f - mean_f) * (y - mean_y) for f, y in zip(fs, ys))
        a = sxy / sxx
        if a < 0.0:
            continue
        b = mean_y - a * mean_f
        ss_res = sum((y - (a * f + b)) ** 2 for f, y in zip(fs, ys))
        r_squared = max(0.0, min(1.0, 1.0 - ss_res / ss_tot))
        scores.append((name, r_squared))
    if not scores:
        return None
    best_r2 = max(r2 for _, r2 in scores)
    for name, r2 in scores:
        if r2 >= best_r2 - 0.001:
            return (name, r2)
    return scores[0]


def _profile_seed(seed: int, idx: int) -> int:
    payload = repr((seed, "profile", idx)).encode("utf-8", "surrogatepass")
    return int.from_bytes(hashlib.sha256(payload).digest()[:8], "big")


def _extract_measure(old_stats: Any, new_stats: Any) -> _Measured | None:
    if old_stats is None or new_stats is None:
        return None
    try:
        if getattr(old_stats, "kind", None) != "return":
            return None
        if getattr(new_stats, "kind", None) != "return":
            return None
        old_cpu = float(old_stats.cpu_median_us)
        new_cpu = float(new_stats.cpu_median_us)
        old_iqr = float(old_stats.cpu_iqr_us)
        new_iqr = float(new_stats.cpu_iqr_us)
        if not all(math.isfinite(v) and v >= 0.0 for v in (old_cpu, new_cpu, old_iqr, new_iqr)):
            return None
        return _Measured(
            old_peak=int(old_stats.peak_mem_bytes),
            new_peak=int(new_stats.peak_mem_bytes),
            old_cpu=old_cpu,
            new_cpu=new_cpu,
            old_iqr=old_iqr,
            new_iqr=new_iqr,
            old_opcodes=_opcodes_of(old_stats),
            new_opcodes=_opcodes_of(new_stats),
        )
    except Exception:
        return None


def _select_mem_point(points: list[_Measured], cfg: Config) -> _Measured:
    best: _Measured | None = None
    best_ratio: float | None = None
    for point in points:
        if point.old_peak <= 0:
            continue
        if point.new_peak - point.old_peak < cfg.min_mem_delta_bytes:
            continue
        ratio = point.new_peak / point.old_peak
        if best is None or ratio > best_ratio:
            best = point
            best_ratio = ratio
    if best is not None:
        return best
    fallback = points[0]
    for point in points[1:]:
        if point.new_peak > fallback.new_peak:
            fallback = point
    return fallback


def _select_cpu_point(points: list[_Measured], cfg: Config) -> _Measured:
    best: _Measured | None = None
    best_ratio: float | None = None
    for point in points:
        if point.old_cpu <= 0 or point.new_cpu < cfg.min_cpu_us:
            continue
        ratio = point.new_cpu / point.old_cpu
        if best is None or ratio > best_ratio:
            best = point
            best_ratio = ratio
    if best is not None:
        return best
    fallback = points[0]
    for point in points[1:]:
        if point.new_cpu > fallback.new_cpu:
            fallback = point
    return fallback


def _select_opcode_point(points: list[_Measured], cfg: Config) -> _Measured | None:
    best: _Measured | None = None
    best_ratio: float | None = None
    for point in points:
        if point.old_opcodes is None or point.new_opcodes is None:
            continue
        if point.old_opcodes <= 0 or point.new_opcodes < cfg.min_opcodes:
            continue
        ratio = point.new_opcodes / point.old_opcodes
        if best is None or ratio > best_ratio:
            best = point
            best_ratio = ratio
    if best is not None:
        return best
    fallback: _Measured | None = None
    for point in points:
        if point.new_opcodes is None:
            continue
        if fallback is None or point.new_opcodes > fallback.new_opcodes:
            fallback = point
    return fallback


def profile_function(
    pair: FunctionPair,
    old: Any,
    new: Any,
    samples: list[tuple[tuple, dict]],
    cfg: Config,
    seed: int,
) -> ResourceProfile | None:
    try:
        return _profile_function(pair, old, new, samples, cfg, seed)
    except Exception:
        return None


def _profile_function(
    pair: FunctionPair,
    old: Any,
    new: Any,
    samples: list[tuple[tuple, dict]],
    cfg: Config,
    seed: int,
) -> ResourceProfile | None:
    if not cfg.profile_resources or not samples:
        return None
    old_profile = getattr(old, "profile", None)
    new_profile = getattr(new, "profile", None)
    if not callable(old_profile) or not callable(new_profile):
        return None
    old_module = module_name(pair.old_path or pair.path)
    new_module = module_name(pair.path)
    qualname = pair.qualname
    started = time.monotonic()
    total_budget = max(0.0, float(cfg.profile_budget_s))
    deadline = started + total_budget
    sample_deadline = started + total_budget * 0.5
    op_budget = min(0.5, max(0.0, float(cfg.timeout_s) * 0.75))
    repeats = _REPEATS

    def call_profile(profile_fn: Any, module: str, args: tuple, kwargs: dict,
                     call_seed: int) -> Any:
        try:
            return profile_fn(
                module, qualname, args, kwargs, call_seed, cfg.timeout_s,
                repeats=repeats, budget_s=op_budget,
            )
        except Exception:
            return None

    def kind_of(stats: Any) -> str | None:
        if stats is None:
            return None
        try:
            return getattr(stats, "kind", None)
        except Exception:
            return None

    sampled_points: list[_Measured] = []
    for idx, (args, kwargs) in enumerate(samples):
        if time.monotonic() >= sample_deadline or time.monotonic() >= deadline:
            break
        call_seed = _profile_seed(seed, idx)
        old_stats = call_profile(old_profile, old_module, args, kwargs, call_seed)
        if kind_of(old_stats) != "return":
            continue
        if time.monotonic() >= deadline:
            break
        new_stats = call_profile(new_profile, new_module, args, kwargs, call_seed)
        measure = _extract_measure(old_stats, new_stats)
        if measure is None:
            continue
        sampled_points.append(measure)

    scaling_points: list[tuple[int, _Measured]] = []
    scaling_probe: ScalingProbe | None = None
    selection = select_scalable_param(pair, samples)
    rep = _representative_sample(samples)
    if selection is not None and rep is not None:
        param_name, sample_val, sizes = selection
        rep_args, rep_kwargs = rep
        for size_idx, size in enumerate(sizes):
            if time.monotonic() >= deadline:
                break
            scaled = scale_value(sample_val, size, distinct=True)
            if scaled is None:
                break
            replaced = _replace_param(pair, rep_args, rep_kwargs, param_name, scaled)
            if replaced is None:
                break
            s_args, s_kwargs = replaced
            call_seed = _profile_seed(seed, 10000 + size_idx)
            old_stats = call_profile(old_profile, old_module, s_args, s_kwargs, call_seed)
            if old_stats is None:
                break
            if time.monotonic() >= deadline:
                break
            new_stats = call_profile(new_profile, new_module, s_args, s_kwargs, call_seed)
            if new_stats is None:
                break
            if kind_of(old_stats) == "raise" and kind_of(new_stats) == "raise":
                fallback = scale_value(sample_val, size, distinct=False)
                if fallback is None:
                    break
                replaced = _replace_param(pair, rep_args, rep_kwargs, param_name, fallback)
                if replaced is None:
                    break
                s_args, s_kwargs = replaced
                old_stats = call_profile(old_profile, old_module, s_args, s_kwargs, call_seed)
                if old_stats is None:
                    break
                if time.monotonic() >= deadline:
                    break
                new_stats = call_profile(new_profile, new_module, s_args, s_kwargs, call_seed)
                if new_stats is None:
                    break
            measure = _extract_measure(old_stats, new_stats)
            if measure is None:
                break
            scaling_points.append((size, measure))
            if (
                measure.old_peak > _MAX_SCALING_MEM
                or measure.new_peak > _MAX_SCALING_MEM
                or (
                    measure.old_opcodes is not None
                    and measure.old_opcodes > _MAX_SCALING_OPCODES
                )
                or (
                    measure.new_opcodes is not None
                    and measure.new_opcodes > _MAX_SCALING_OPCODES
                )
            ):
                break
        if scaling_points:
            points = tuple(
                ScalingPoint(
                    size=size,
                    old_peak_mem_bytes=measure.old_peak,
                    new_peak_mem_bytes=measure.new_peak,
                    old_cpu_us=measure.old_cpu,
                    new_cpu_us=measure.new_cpu,
                    old_opcodes=measure.old_opcodes,
                    new_opcodes=measure.new_opcodes,
                )
                for size, measure in scaling_points
            )
            old_cpu_growth: float | None = None
            new_cpu_growth: float | None = None
            old_mem_growth: float | None = None
            new_mem_growth: float | None = None
            old_opcode_growth: float | None = None
            new_opcode_growth: float | None = None
            cpu_scaling_regressed = False
            opcode_scaling_regressed = False
            if len(scaling_points) >= 2:
                s2, m2 = scaling_points[-1]
                s1, m1 = scaling_points[-2]
                for cand_s, cand_m in reversed(scaling_points[:-1]):
                    if cand_s > 0 and s2 / cand_s >= 4.0:
                        s1, m1 = cand_s, cand_m
                        break
                if s1 > 0 and s2 > s1:
                    size_factor = s2 / s1
                    norm_exp = math.log(4.0) / math.log(size_factor) if size_factor > 1 else 1.0
                    if m1.old_cpu > 0 and m2.old_cpu > 0:
                        old_cpu_growth = (m2.old_cpu / m1.old_cpu) ** norm_exp
                    if m1.new_cpu > 0 and m2.new_cpu > 0:
                        new_cpu_growth = (m2.new_cpu / m1.new_cpu) ** norm_exp
                    if m1.old_peak > 0 and m2.old_peak > 0:
                        old_mem_growth = (m2.old_peak / m1.old_peak) ** norm_exp
                    if m1.new_peak > 0 and m2.new_peak > 0:
                        new_mem_growth = (m2.new_peak / m1.new_peak) ** norm_exp
                    if (
                        m1.old_opcodes is not None
                        and m2.old_opcodes is not None
                        and m1.old_opcodes > 0
                        and m2.old_opcodes > 0
                    ):
                        old_opcode_growth = (m2.old_opcodes / m1.old_opcodes) ** norm_exp
                    if (
                        m1.new_opcodes is not None
                        and m2.new_opcodes is not None
                        and m1.new_opcodes > 0
                        and m2.new_opcodes > 0
                    ):
                        new_opcode_growth = (m2.new_opcodes / m1.new_opcodes) ** norm_exp
                    cpu_scaling_regressed = bool(
                        old_cpu_growth is not None
                        and new_cpu_growth is not None
                        and new_cpu_growth >= max(old_cpu_growth, 1.0) * 2.5
                        and new_cpu_growth >= 3.5
                        and m2.new_cpu >= 2000.0
                    )
                    opcode_scaling_regressed = bool(
                        old_opcode_growth is not None
                        and new_opcode_growth is not None
                        and m2.new_opcodes is not None
                        and new_opcode_growth >= max(old_opcode_growth, 1.0) * 2.5
                        and new_opcode_growth >= 3.5
                        and m2.new_opcodes >= cfg.min_opcodes
                    )
            scaling_regression = opcode_scaling_regressed or cpu_scaling_regressed
            has_opcode_points = any(
                m.old_opcodes is not None and m.new_opcodes is not None
                for _, m in scaling_points
            )
            if has_opcode_points and not (cpu_scaling_regressed and not opcode_scaling_regressed):
                fit_metric = "opcodes"
            else:
                fit_metric = "cpu_us"
            fit_sizes: list[int]
            old_fit_values: list[float]
            new_fit_values: list[float]
            if fit_metric == "opcodes":
                fit_sizes = []
                old_fit_values = []
                new_fit_values = []
                for size, m in scaling_points:
                    if m.old_opcodes is None or m.new_opcodes is None:
                        continue
                    fit_sizes.append(size)
                    old_fit_values.append(float(m.old_opcodes))
                    new_fit_values.append(float(m.new_opcodes))
            else:
                fit_sizes = [size for size, _ in scaling_points]
                old_fit_values = [m.old_cpu for _, m in scaling_points]
                new_fit_values = [m.new_cpu for _, m in scaling_points]
            old_fit = fit_complexity_class(fit_sizes, old_fit_values)
            new_fit = fit_complexity_class(fit_sizes, new_fit_values)
            old_class = old_fit[0] if old_fit is not None else None
            old_r_squared = old_fit[1] if old_fit is not None else None
            new_class = new_fit[0] if new_fit is not None else None
            new_r_squared = new_fit[1] if new_fit is not None else None
            scaling_probe = ScalingProbe(
                param=param_name,
                sizes=tuple(size for size, _ in scaling_points),
                points=points,
                old_cpu_growth=old_cpu_growth,
                new_cpu_growth=new_cpu_growth,
                old_mem_growth=old_mem_growth,
                new_mem_growth=new_mem_growth,
                scaling_regression=scaling_regression,
                old_opcode_growth=old_opcode_growth,
                new_opcode_growth=new_opcode_growth,
                old_class=old_class,
                new_class=new_class,
                old_r_squared=old_r_squared,
                new_r_squared=new_r_squared,
                fit_metric=fit_metric,
            )

    all_points = sampled_points + [measure for _, measure in scaling_points]
    if not all_points:
        return None

    mem_point = _select_mem_point(all_points, cfg)
    old_peak = mem_point.old_peak
    new_peak = mem_point.new_peak
    mem_ratio = (new_peak / old_peak) if old_peak > 0 else None
    mem_regression = bool(
        mem_ratio is not None
        and mem_ratio >= cfg.mem_regression_ratio
        and (new_peak - old_peak) >= cfg.min_mem_delta_bytes
    )

    cpu_point = _select_cpu_point(all_points, cfg)
    old_cpu = cpu_point.old_cpu
    new_cpu = cpu_point.new_cpu
    cpu_ratio = (new_cpu / old_cpu) if old_cpu > 0 else None
    cpu_regression = bool(
        cpu_ratio is not None
        and cpu_ratio >= cfg.cpu_regression_ratio
        and new_cpu >= cfg.min_cpu_us
    )

    opcode_point = _select_opcode_point(all_points, cfg)
    if opcode_point is not None:
        old_opcodes = opcode_point.old_opcodes
        new_opcodes = opcode_point.new_opcodes
    else:
        old_opcodes = None
        new_opcodes = None
    opcode_ratio = (
        (new_opcodes / old_opcodes)
        if (
            old_opcodes is not None
            and old_opcodes > 0
            and new_opcodes is not None
        )
        else None
    )
    opcode_regression = bool(
        opcode_ratio is not None
        and opcode_ratio >= cfg.opcode_regression_ratio
        and new_opcodes is not None
        and new_opcodes >= cfg.min_opcodes
    )

    scaling_flag = bool(scaling_probe is not None and scaling_probe.scaling_regression)
    note: str | None = None
    if mem_regression or cpu_regression or opcode_regression or scaling_flag:
        parts: list[str] = []
        if mem_regression:
            parts.append("memory")
        if cpu_regression:
            parts.append("CPU")
        if opcode_regression:
            parts.append("opcodes")
        if scaling_flag:
            parts.append("scaling")
        note = f"empirical {'/'.join(parts)} increase observed; not a complexity proof"

    return ResourceProfile(
        samples_profiled=len(sampled_points),
        old_peak_mem_bytes=old_peak,
        new_peak_mem_bytes=new_peak,
        mem_ratio=mem_ratio,
        mem_regression=mem_regression,
        old_cpu_median_us=old_cpu,
        new_cpu_median_us=new_cpu,
        cpu_ratio=cpu_ratio,
        cpu_regression=cpu_regression,
        old_cpu_iqr_us=cpu_point.old_iqr,
        new_cpu_iqr_us=cpu_point.new_iqr,
        old_opcodes=old_opcodes,
        new_opcodes=new_opcodes,
        opcode_ratio=opcode_ratio,
        opcode_regression=opcode_regression,
        scaling=scaling_probe,
        note=note,
    )

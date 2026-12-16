"""Load seam.toml (PRD FR18). Unknown keys fail fast with the key name."""
from __future__ import annotations

import dataclasses
import math
import tomllib
from pathlib import Path
from typing import Any

from seam_diff.model import Config

CONFIG_FILE = "seam.toml"


class ConfigError(ValueError):
    pass


_FIELDS = {f.name: f for f in dataclasses.fields(Config)}
_BOOL_KEYS = frozenset({"profile_resources", "fail_on_resource_regression", "worker_sandbox"})
_POS_FLOAT_KEYS = frozenset(
    {"mem_regression_ratio", "cpu_regression_ratio", "opcode_regression_ratio", "profile_budget_s"}
)
_NONNEG_FLOAT_KEYS = frozenset({"min_cpu_us"})
_NONNEG_INT_KEYS = frozenset({"min_mem_delta_bytes", "min_opcodes"})
_POS_INT_KEYS = frozenset({"worker_mem_limit_mb"})


def _is_finite_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def parse_config(data: dict[str, Any]) -> Config:
    kwargs: dict[str, Any] = {}
    for key, value in data.items():
        if key not in _FIELDS:
            raise ConfigError(f"unknown config key: {key}")
        if key in ("pure", "exclude"):
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ConfigError(f"{key} must be a list of strings")
            value = tuple(value)
        elif key == "strategies":
            if not isinstance(value, dict) or not all(
                isinstance(params, dict) and all(isinstance(e, str) for e in params.values())
                for params in value.values()
            ):
                raise ConfigError("strategies must map function ids to tables of param = expression")
            value = {fid: dict(params) for fid, params in value.items()}
        elif key in _BOOL_KEYS:
            if not isinstance(value, bool):
                raise ConfigError(f"{key} must be a boolean")
        elif key in _POS_FLOAT_KEYS:
            if not _is_finite_number(value) or value <= 0:
                raise ConfigError(f"{key} must be a positive finite number")
            value = float(value)
        elif key in _NONNEG_FLOAT_KEYS:
            if not _is_finite_number(value) or value < 0:
                raise ConfigError(f"{key} must be a non-negative finite number")
            value = float(value)
        elif key in _NONNEG_INT_KEYS:
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ConfigError(f"{key} must be a non-negative integer")
        elif key in _POS_INT_KEYS:
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ConfigError(f"{key} must be a positive integer")
        kwargs[key] = value
    return Config(**kwargs)


def load_config(root: Path) -> Config:
    path = root / CONFIG_FILE
    if not path.exists():
        return Config()
    with path.open("rb") as f:
        return parse_config(tomllib.load(f))


FAST_MODEL = "auto"  # the Fireworks router id; the router picks the underlying model
FAST_MODEL_ENV = "SEAM_FAST_MODEL"


def fast_model(cfg: Config) -> str:
    import os

    return cfg.fast_model or os.environ.get(FAST_MODEL_ENV) or FAST_MODEL

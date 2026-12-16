"""Load seam.toml (PRD FR18). Unknown keys fail fast with the key name."""
from __future__ import annotations

import dataclasses
import tomllib
from pathlib import Path
from typing import Any

from seam_diff.model import Config

CONFIG_FILE = "seam.toml"


class ConfigError(ValueError):
    pass


_FIELDS = {f.name: f for f in dataclasses.fields(Config)}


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

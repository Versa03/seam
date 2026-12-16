import pytest

from seam_diff.config import ConfigError, parse_config


def test_unknown_key_names_the_key():
    with pytest.raises(ConfigError, match="unknown config key: max_exampels"):
        parse_config({"max_exampels": 3})


def test_strategies_and_pure_parse():
    cfg = parse_config({"pure": ["a.py::f"], "strategies": {"a.py::f": {"x": "st.integers()"}}})
    assert cfg.pure == ("a.py::f",)
    assert cfg.strategies["a.py::f"]["x"] == "st.integers()"


def test_resource_config_defaults_and_validation():
    cfg = parse_config({})
    assert cfg.profile_resources is True
    assert cfg.mem_regression_ratio == 3.0
    assert cfg.cpu_regression_ratio == 5.0
    assert cfg.opcode_regression_ratio == 5.0
    assert cfg.min_mem_delta_bytes == 65536
    assert cfg.min_cpu_us == 500.0
    assert cfg.min_opcodes == 500
    assert cfg.fail_on_resource_regression is False
    assert cfg.profile_budget_s == 3.0
    assert cfg.worker_sandbox is True
    assert cfg.worker_mem_limit_mb == 1024

    custom = parse_config(
        {
            "profile_resources": False,
            "mem_regression_ratio": 4,
            "cpu_regression_ratio": 7.5,
            "opcode_regression_ratio": 8,
            "min_mem_delta_bytes": 1024,
            "min_cpu_us": 250,
            "min_opcodes": 1000,
            "fail_on_resource_regression": True,
            "profile_budget_s": 5,
            "worker_sandbox": False,
            "worker_mem_limit_mb": 512,
        }
    )
    assert custom.profile_resources is False
    assert custom.mem_regression_ratio == 4.0
    assert custom.cpu_regression_ratio == 7.5
    assert custom.opcode_regression_ratio == 8.0
    assert custom.min_mem_delta_bytes == 1024
    assert custom.min_cpu_us == 250.0
    assert custom.min_opcodes == 1000
    assert custom.fail_on_resource_regression is True
    assert custom.profile_budget_s == 5.0
    assert custom.worker_sandbox is False
    assert custom.worker_mem_limit_mb == 512

    for bad in (
        {"profile_resources": "true"},
        {"fail_on_resource_regression": 1},
        {"worker_sandbox": "false"},
        {"mem_regression_ratio": 0},
        {"mem_regression_ratio": True},
        {"cpu_regression_ratio": -1.0},
        {"cpu_regression_ratio": float("nan")},
        {"opcode_regression_ratio": 0},
        {"opcode_regression_ratio": True},
        {"min_mem_delta_bytes": -1},
        {"min_mem_delta_bytes": True},
        {"min_mem_delta_bytes": 1.5},
        {"min_opcodes": -1},
        {"min_opcodes": True},
        {"min_cpu_us": -0.1},
        {"profile_budget_s": 0},
        {"worker_mem_limit_mb": 0},
        {"worker_mem_limit_mb": -128},
        {"worker_mem_limit_mb": True},
        {"worker_mem_limit_mb": 256.5},
    ):
        with pytest.raises(ConfigError):
            parse_config(bad)

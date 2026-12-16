import pytest

from seam_diff.config import ConfigError, parse_config


def test_unknown_key_names_the_key():
    with pytest.raises(ConfigError, match="unknown config key: max_exampels"):
        parse_config({"max_exampels": 3})


def test_strategies_and_pure_parse():
    cfg = parse_config({"pure": ["a.py::f"], "strategies": {"a.py::f": {"x": "st.integers()"}}})
    assert cfg.pure == ("a.py::f",)
    assert cfg.strategies["a.py::f"]["x"] == "st.integers()"

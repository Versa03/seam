"""The sweep's ground-truth oracle: its own comparison, independent of seam_diff.normalize and seam_diff.compare."""
import ast

from tools.oracle import canon, run_job

OLD = "def f(x: int) -> int:\n    if x > 3:\n        return 1\n    return 0\n"


def test_canon_keeps_float_sign_and_matches_nan():
    assert canon(0.0) != canon(-0.0)
    assert canon(float("nan")) == canon(float("nan"))


def test_canon_sees_type_changes_but_not_set_order():
    assert canon(1) != canon(1.0)
    assert canon(True) != canon(1)
    assert canon({"b", "a", "c"}) == canon({"c", "a", "b"})
    assert canon([1, 2]) != canon((1, 2))


def test_canon_drains_generators_and_records_the_end():
    def gen(n):
        yield from range(n)

    assert canon(gen(3)) == ["iter", "generator", [canon(0), canon(1), canon(2)], "exhausted"]
    assert canon(gen(5000))[3] == "open"


def _job(new_src: str) -> dict:
    return {"old_src": OLD, "new_src": new_src, "function": "f", "strategy": {}, "examples": 3000,
            "seeds": [1, 2], "timeout_s": 2}


def test_identical_behavior_has_no_difference():
    assert run_job(_job(OLD.replace("x > 3", "3 < x")))["outcome"] == "no_difference"


def test_boundary_flip_is_found():
    result = run_job(_job(OLD.replace("x > 3", "x >= 3")))
    assert result["outcome"] == "difference"
    assert result["input"] == "((3,), {})"


def test_exception_class_swap_is_found_and_message_is_ignored():
    old = "def f(x: int) -> int:\n    raise ValueError('a')\n"
    same = {**_job(""), "old_src": old, "new_src": old.replace("'a'", "'b'")}
    swapped = {**_job(""), "old_src": old, "new_src": old.replace("ValueError", "TypeError")}
    assert run_job(same)["outcome"] == "no_difference"
    assert run_job(swapped)["outcome"] == "difference"


def test_argument_mutation_is_found():
    old = "def f(xs: list[int]) -> None:\n    return None\n"
    new = "def f(xs: list[int]) -> None:\n    xs.append(1)\n    return None\n"
    assert run_job({**_job(""), "old_src": old, "new_src": new})["outcome"] == "difference"


def test_system_exit_is_recorded_as_a_raise():
    old = "def f(x: int) -> int:\n    raise SystemExit(1)\n"
    result = run_job({**_job(""), "old_src": old, "new_src": old.replace("SystemExit(1)", "ValueError()")})
    assert result["outcome"] == "difference"
    assert result["old"][:2] == ["raise", "SystemExit"]


def test_difference_without_overrides_names_the_unrestricted_pass():
    old = "def f(x: int) -> int:\n    if x > 3:\n        return 1\n    return 0\n"
    new = "def f(x: int) -> int:\n    if x > 3000:\n        return 1\n    return 0\n"
    job = {**_job(new), "strategy": {"x": "st.integers(0, 3)"}}
    result = run_job(job)
    assert result["outcome"] == "difference"
    assert result["pass"] == "unrestricted"
    (x,), _ = ast.literal_eval(result["input"])
    assert 4 <= x <= 3000


def test_difference_inside_overrides_names_the_fixture_pass():
    old = "def f(x: int) -> int:\n    if x > 3:\n        return 1\n    return 0\n"
    new = "def f(x: int) -> int:\n    if x > 3000:\n        return 1\n    return 0\n"
    job = {**_job(new), "strategy": {"x": "st.integers(0, 10)"}}
    result = run_job(job)
    assert result["outcome"] == "difference"
    assert result["pass"] == "fixture"


def test_identical_pair_with_overrides_runs_both_passes_without_a_difference():
    old = "def f(x: int) -> int:\n    if x > 3:\n        return 1\n    return 0\n"
    job = {**_job(old.replace("x > 3", "3 < x")), "strategy": {"x": "st.integers(0, 10)"}}
    result = run_job(job)
    assert result["outcome"] == "no_difference"
    assert result["examples"] == 3000 * 2 * 2


def test_unrestricted_pass_is_skipped_when_annotations_give_no_strategy():
    old = "def f(x, y: int) -> int:\n    return x + y\n"
    new = "def f(x, y: int) -> int:\n    return y + x\n"
    job = {**_job(""), "old_src": old, "new_src": new, "strategy": {"x": "st.integers(0, 5)"}}
    assert run_job(job)["outcome"] == "no_difference"

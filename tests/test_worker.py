from __future__ import annotations

import os
import textwrap
import time
from pathlib import Path

import pytest

from seam_diff.normalize import normalize
from seam_diff.pool import LoadResult, WorkerHandle, WorkerPool

TARGET_SRC = textwrap.dedent(
    """\
    def plain(x):
        return x + 1


    def boom(x):
        raise ValueError("bad " + str(x))


    def mutate(items):
        items.append(99)
        return items


    def loud(n):
        for i in range(n):
            print("noise", i)
        return n


    def spin():
        while True:
            pass


    def die():
        import os
        os._exit(5)


    def write_file(path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("data")
        return "wrote"


    def sneaky_write(path):
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("data")
        except BaseException:
            pass
        return "ok"


    def hashed(x):
        return hash(x)


    def gen():
        yield 1
        yield 2


    def probe_loaded(name):
        import sys
        return name in sys.modules


    def ask_input():
        return input()


    class BadIntRuntime(int):
        def __int__(self):
            raise RuntimeError("no int")


    class BadIntExit(int):
        def __int__(self):
            raise SystemExit(7)


    def bad_int_runtime():
        return BadIntRuntime(3)


    def bad_int_exit():
        return BadIntExit(4)


    def huge_int_set():
        return {10 ** 5000}


    def gen_truncated_write(path):
        try:
            for i in range(1500):
                yield i
        finally:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("leaked")


    class DelWriter:
        def __init__(self, path):
            self.path = path

        def __del__(self):
            try:
                with open(self.path, "w", encoding="utf-8") as fh:
                    fh.write("leaked")
            except BaseException:
                pass


    def return_del_writer(path):
        return DelWriter(path)


    def do_truncate(path):
        import os
        os.truncate(path, 0)
        return "ok"


    def do_link(src, dst):
        import os
        os.link(src, dst)
        return "ok"


    def do_sqlite(path):
        import sqlite3
        con = sqlite3.connect(path)
        con.close()
        return "ok"


    class C:
        @staticmethod
        def m(x):
            return x * 2
    """
)

PROFILE_SRC = textwrap.dedent(
    """\
    import tracemalloc

    _gen_count = 0
    _gen_closed = 0
    _io_calls = 0
    _trace_flags = []
    _seen = []


    def build_grid(n):
        return [[i * j for j in range(20)] for i in range(n)]


    def stream_gen(n):
        for i in range(n):
            yield [i] * 10


    def materialize_strings(n):
        return [str(i) for i in range(n)]


    def slow_sum(n):
        total = 0
        for i in range(n):
            total += i
        return total


    def counting_gen(n):
        global _gen_count, _gen_closed
        try:
            for i in range(n):
                _gen_count += 1
                yield i
        finally:
            _gen_closed += 1


    def reset_gen_stats():
        global _gen_count, _gen_closed
        _gen_count = 0
        _gen_closed = 0
        return 0


    def read_gen_stats():
        return f"{_gen_count}:{_gen_closed}"


    def record_tracing(n):
        _trace_flags.append(tracemalloc.is_tracing())
        return n


    def reset_trace_flags():
        _trace_flags.clear()
        return 0


    def read_trace_flags():
        return "".join("1" if flag else "0" for flag in _trace_flags)


    def reset_io():
        global _io_calls
        _io_calls = 0
        return 0


    def io_on_call(path, which):
        global _io_calls
        _io_calls += 1
        if _io_calls == which:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("x")
        return _io_calls


    def gen_write_on_close(path):
        try:
            for i in range(1500):
                yield i
        finally:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("x")


    def reset_seen():
        _seen.clear()
        return 0


    def record_state(items):
        import random
        items.append(1)
        _seen.append((len(items), random.random()))
        return len(items)


    def read_seen():
        return list(_seen)


    def boom(x):
        raise ValueError("bad " + str(x))


    def op_linear(n):
        total = 0
        for i in range(n):
            total += i
        return total


    def op_quadratic(n):
        count = 0
        for i in range(n):
            for j in range(n):
                count += 1
        return count


    def op_set_sum(n):
        values = {i % 97 for i in range(n)}
        total = 0
        for value in values:
            total += value
        return total


    def op_gen(n):
        for i in range(n):
            yield i * 2


    def hook_state():
        import sys
        return f"{sys.gettrace() is None}:{sys.getprofile() is None}"


    def record_hook_flags(n):
        import sys
        _trace_flags.append(sys.gettrace() is None and sys.getprofile() is None)
        return n
    """
)

BAD_IMPORT_SRC = "raise RuntimeError('nope at import')\n"
AUX_SRC = "def marker():\n    return 1\n"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    root.mkdir()
    (root / "target.py").write_text(TARGET_SRC, encoding="utf-8")
    (root / "bad_import.py").write_text(BAD_IMPORT_SRC, encoding="utf-8")
    (root / "aux.py").write_text(AUX_SRC, encoding="utf-8")
    (root / "profile_mod.py").write_text(PROFILE_SRC, encoding="utf-8")
    return root


@pytest.fixture
def pool(repo: Path):
    with WorkerPool(repo, repo) as active:
        yield active


def test_plain_return(pool: WorkerPool):
    obs = pool.old.call("target", "plain", (41,), {}, 7, 5.0)
    assert obs.kind == "return"
    assert obs.value_nf == normalize(42)
    assert obs.value_repr == "42"
    assert obs.mutated_nf == normalize(((41,), {}))
    assert obs.exc_type is None
    assert obs.exc_msg is None
    assert obs.io_event is None


def test_raises_value_error(pool: WorkerPool):
    obs = pool.old.call("target", "boom", (3,), {}, 1, 5.0)
    assert obs.kind == "raise"
    assert obs.exc_type == "builtins.ValueError"
    assert obs.exc_msg == "bad 3"
    assert obs.value_nf is None


def test_mutates_list_argument(pool: WorkerPool):
    obs = pool.old.call("target", "mutate", ([1, 2],), {}, 1, 5.0)
    assert obs.kind == "return"
    assert obs.value_nf == normalize([1, 2, 99])
    assert obs.mutated_nf == normalize((([1, 2, 99],), {}))
    assert obs.mutated_nf != normalize((([1, 2],), {}))


def test_loud_prints_keep_frames_intact(pool: WorkerPool):
    obs = pool.old.call("target", "loud", (3000,), {}, 1, 10.0)
    assert obs.kind == "return"
    assert obs.value_nf == normalize(3000)
    obs2 = pool.old.call("target", "plain", (1,), {}, 1, 5.0)
    assert obs2.kind == "return"
    assert obs2.value_nf == normalize(2)


def test_timeout_restarts_and_replays_loads(pool: WorkerPool):
    handle = pool.old
    assert handle.load("target", "spin") == LoadResult(True)
    assert handle.load("target", "plain") == LoadResult(True)
    assert handle.load("target", "probe_loaded") == LoadResult(True)
    assert handle.load("aux", "marker") == LoadResult(True)
    loaded_before = handle.call("target", "probe_loaded", ("aux",), {}, 1, 5.0)
    assert loaded_before.kind == "return"
    assert loaded_before.value_nf == normalize(True)
    before = list(handle.pids)
    obs = handle.call("target", "spin", (), {}, 1, timeout_s=0.5)
    assert obs.kind == "timeout"
    assert len(handle.pids) > len(before)
    obs2 = handle.call("target", "plain", (5,), {}, 1, timeout_s=5.0)
    assert obs2.kind == "return"
    assert obs2.value_nf == normalize(6)
    loaded_after = handle.call("target", "probe_loaded", ("aux",), {}, 1, 5.0)
    assert loaded_after.kind == "return"
    assert loaded_after.value_nf == normalize(True)


def test_crash_restarts_and_handle_still_works(pool: WorkerPool):
    handle = pool.old
    assert handle.load("target", "die") == LoadResult(True)
    assert handle.load("target", "plain") == LoadResult(True)
    obs = handle.call("target", "die", (), {}, 1, timeout_s=5.0)
    assert obs.kind == "crash"
    obs2 = handle.call("target", "plain", (1,), {}, 1, timeout_s=5.0)
    assert obs2.kind == "return"
    assert obs2.value_nf == normalize(2)


def test_write_blocked_and_file_absent(pool: WorkerPool, tmp_path: Path):
    handle = pool.old
    assert handle.load("target", "write_file") == LoadResult(True)
    out = tmp_path / "written.txt"
    obs = handle.call("target", "write_file", (str(out),), {}, 1, 5.0)
    assert obs.kind == "io"
    assert obs.io_event == "open"
    assert not out.exists()


def test_swallowed_io_exception_still_reports_io(pool: WorkerPool, tmp_path: Path):
    handle = pool.old
    assert handle.load("target", "sneaky_write") == LoadResult(True)
    out = tmp_path / "sneaky.txt"
    obs = handle.call("target", "sneaky_write", (str(out),), {}, 1, 5.0)
    assert obs.kind == "io"
    assert obs.io_event == "open"
    assert not out.exists()
    assert obs.value_nf == normalize("ok")


def test_hash_seeds_differ_between_old_and_new(pool: WorkerPool):
    assert pool.old.load("target", "hashed") == LoadResult(True)
    assert pool.new.load("target", "hashed") == LoadResult(True)
    a = pool.old.call("target", "hashed", ("a",), {}, 1, 5.0)
    b = pool.new.call("target", "hashed", ("a",), {}, 1, 5.0)
    assert a.kind == "return"
    assert b.kind == "return"
    assert isinstance(a.value_nf[2], int)
    assert isinstance(b.value_nf[2], int)
    assert a.value_nf != b.value_nf


def test_import_failed_and_not_found(pool: WorkerPool):
    handle = pool.old
    res = handle.load("bad_import", "f")
    assert res.ok is False
    assert res.error == "import_failed"
    assert res.detail

    res2 = handle.load("target", "missing_fn")
    assert res2.ok is False
    assert res2.error == "not_found"

    res3 = handle.load("target", "C.nope")
    assert res3.ok is False
    assert res3.error == "not_found"


def test_staticmethod_reached_through_class(pool: WorkerPool):
    handle = pool.old
    assert handle.load("target", "C.m") == LoadResult(True)
    obs = handle.call("target", "C.m", (3,), {}, 1, 5.0)
    assert obs.kind == "return"
    assert obs.value_nf == normalize(6)


def test_generator_result_consumed(pool: WorkerPool):
    handle = pool.old
    assert handle.load("target", "gen") == LoadResult(True)
    obs = handle.call("target", "gen", (), {}, 1, 5.0)
    assert obs.kind == "return"
    assert obs.value_nf[0] == "gen"
    items, terminal = obs.value_nf[2]
    assert items == [normalize(1), normalize(2)]
    assert terminal == ("stop",)


def test_truncated_generator_close_stays_guarded(pool: WorkerPool, tmp_path: Path):
    handle = pool.old
    assert handle.load("target", "gen_truncated_write") == LoadResult(True)
    out = tmp_path / "gen_leak.txt"
    obs = handle.call("target", "gen_truncated_write", (str(out),), {}, 1, 5.0)
    assert obs.kind == "io"
    assert obs.io_event == "open"
    assert not out.exists()
    assert obs.value_nf[0] == "gen"
    assert obs.value_nf[2][1] == ("truncated",)


def test_returned_object_del_stays_guarded(pool: WorkerPool, tmp_path: Path):
    handle = pool.old
    assert handle.load("target", "return_del_writer") == LoadResult(True)
    out = tmp_path / "del_leak.txt"
    obs = handle.call("target", "return_del_writer", (str(out),), {}, 1, 5.0)
    assert obs.kind == "io"
    assert obs.io_event == "open"
    assert not out.exists()


def test_huge_int_set_returns_observation(pool: WorkerPool):
    handle = pool.old
    assert handle.load("target", "huge_int_set") == LoadResult(True)
    obs = handle.call("target", "huge_int_set", (), {}, 1, 5.0)
    assert obs.kind == "return"
    assert obs.value_nf[0] == "set"
    assert len(obs.value_nf[2]) == 1
    follow = handle.call("target", "plain", (1,), {}, 1, 5.0)
    assert follow.kind == "return"
    assert follow.value_nf == normalize(2)


def test_bad_int_subclass_overrides_return_observation(pool: WorkerPool):
    handle = pool.old
    assert handle.load("target", "bad_int_runtime") == LoadResult(True)
    assert handle.load("target", "bad_int_exit") == LoadResult(True)
    obs = handle.call("target", "bad_int_runtime", (), {}, 1, 5.0)
    assert obs.kind == "return"
    assert obs.value_nf[0] == "int"
    assert obs.value_nf[2] == 3
    obs2 = handle.call("target", "bad_int_exit", (), {}, 1, 5.0)
    assert obs2.kind == "return"
    assert obs2.value_nf[0] == "int"
    assert obs2.value_nf[2] == 4
    follow = handle.call("target", "plain", (2,), {}, 1, 5.0)
    assert follow.kind == "return"
    assert follow.value_nf == normalize(3)


def test_truncate_blocked(pool: WorkerPool, tmp_path: Path):
    handle = pool.old
    assert handle.load("target", "do_truncate") == LoadResult(True)
    target_file = tmp_path / "keep.txt"
    target_file.write_text("data", encoding="utf-8")
    obs = handle.call("target", "do_truncate", (str(target_file),), {}, 1, 5.0)
    assert obs.kind == "io"
    assert obs.io_event == "os.truncate"
    assert target_file.read_text(encoding="utf-8") == "data"


def test_link_blocked(pool: WorkerPool, tmp_path: Path):
    import os

    if not hasattr(os, "link"):
        pytest.skip("os.link is not available")
    handle = pool.old
    assert handle.load("target", "do_link") == LoadResult(True)
    src = tmp_path / "src.txt"
    src.write_text("data", encoding="utf-8")
    dst = tmp_path / "dst.txt"
    obs = handle.call("target", "do_link", (str(src), str(dst)), {}, 1, 5.0)
    assert obs.kind == "io"
    assert obs.io_event == "os.link"
    assert not dst.exists()


def test_sqlite_connect_blocked(pool: WorkerPool, tmp_path: Path):
    handle = pool.old
    assert handle.load("target", "do_sqlite") == LoadResult(True)
    db = tmp_path / "created.sqlite"
    obs = handle.call("target", "do_sqlite", (str(db),), {}, 1, 5.0)
    assert obs.kind == "io"
    assert obs.io_event == "sqlite3.connect"
    assert not db.exists()


def test_input_gets_eof(pool: WorkerPool):
    handle = pool.old
    assert handle.load("target", "ask_input") == LoadResult(True)
    started = time.perf_counter()
    obs = handle.call("target", "ask_input", (), {}, 1, 5.0)
    elapsed = time.perf_counter() - started
    assert obs.kind == "raise"
    assert obs.exc_type == "builtins.EOFError"
    assert elapsed < 2.0


def test_cyclic_and_deep_results_return_observations(tmp_path):
    from seam_diff.pool import WorkerHandle

    (tmp_path / "cyc.py").write_text(
        "import os\n"
        "def cyclic_list(x: int):\n    a = [x]\n    a.append(a)\n    return a\n"
        "def cyclic_dict(x: int):\n    d = {}\n    d['self'] = d\n    return d\n"
        "def deep(x: int):\n    v = x\n    for _ in range(1500):\n        v = [v]\n    return v\n"
        "def mutate_into_cycle(a: list):\n    a.append(a)\n    return len(a)\n"
        "class CyclicDelInt(int):\n"
        "    def __del__(self):\n        open(os.path.join('__seam_missing_dir__', 'x.txt'), 'w')\n"
        "def cyclic_scalar(x: int):\n    v = CyclicDelInt(x)\n    v.self = v\n    return 0\n",
        encoding="utf-8",
    )
    h = WorkerHandle(tmp_path, side="old", hash_seed="1")
    h.start()
    try:
        for name, args in (("cyclic_list", (1,)), ("cyclic_dict", (1,)), ("deep", (1,)),
                           ("mutate_into_cycle", ([1],))):
            assert h.load("cyc", name).ok
            obs = h.call("cyc", name, args, {}, 0, 5.0)
            assert obs.kind == "return", (name, obs)
        assert h.load("cyc", "cyclic_scalar").ok
        assert h.call("cyc", "cyclic_scalar", (3,), {}, 0, 5.0).kind == "io"
    finally:
        h.close()


def test_profile_returns_memory_and_cpu_stats(pool: WorkerPool):
    stats = pool.old.profile(
        "profile_mod", "build_grid", (120,), {}, 1, 10.0, repeats=3, budget_s=5.0
    )
    assert stats.kind == "return"
    assert stats.peak_mem_bytes > 0
    assert stats.current_mem_bytes >= 0
    assert stats.peak_mem_bytes >= stats.current_mem_bytes
    assert stats.repeats_run == 3
    assert stats.cpu_median_us >= 0.0
    assert stats.cpu_min_us <= stats.cpu_median_us <= stats.cpu_max_us
    assert stats.cpu_iqr_us >= 0.0
    assert stats.clock == ("perf_counter_ns" if os.name == "nt" else "process_time_ns")
    assert stats.io_event is None
    assert stats.exc_type is None
    assert isinstance(stats.opcodes, int)
    assert stats.opcodes > 0


def test_profile_peak_memory_is_deterministic(pool: WorkerPool, repo: Path):
    handle = pool.old
    first = handle.profile(
        "profile_mod", "build_grid", (120,), {}, 3, 10.0, repeats=2, budget_s=5.0
    )
    second = handle.profile(
        "profile_mod", "build_grid", (120,), {}, 3, 10.0, repeats=2, budget_s=5.0
    )
    assert first.peak_mem_bytes == second.peak_mem_bytes
    other = WorkerHandle(repo, side="new", hash_seed="2")
    other.start()
    try:
        third = other.profile(
            "profile_mod", "build_grid", (120,), {}, 3, 10.0, repeats=2, budget_s=5.0
        )
    finally:
        other.close()
    assert third.peak_mem_bytes == first.peak_mem_bytes


def test_profile_detects_memory_bloat(pool: WorkerPool):
    handle = pool.old
    stream = handle.profile(
        "profile_mod", "stream_gen", (5000,), {}, 1, 10.0, repeats=2, budget_s=5.0
    )
    heavy = handle.profile(
        "profile_mod", "materialize_strings", (5000,), {}, 1, 10.0, repeats=2, budget_s=5.0
    )
    assert stream.kind == "return"
    assert heavy.kind == "return"
    assert heavy.peak_mem_bytes > stream.peak_mem_bytes * 10
    assert heavy.peak_mem_bytes > 100_000


def test_profile_cpu_timing_runs_without_tracemalloc(pool: WorkerPool):
    handle = pool.old
    assert handle.call("profile_mod", "reset_trace_flags", (), {}, 1, 5.0).kind == "return"
    stats = handle.profile(
        "profile_mod", "record_tracing", (1,), {}, 1, 10.0, repeats=3, budget_s=5.0
    )
    assert stats.kind == "return"
    assert stats.repeats_run == 3
    flags = handle.call("profile_mod", "read_trace_flags", (), {}, 1, 5.0)
    assert flags.kind == "return"
    assert flags.value_nf[2] == "010000"


def test_profile_consumes_generators_up_to_1000(pool: WorkerPool):
    handle = pool.old
    assert handle.call("profile_mod", "reset_gen_stats", (), {}, 1, 5.0).kind == "return"
    stats = handle.profile(
        "profile_mod", "counting_gen", (1500,), {}, 1, 10.0, repeats=2, budget_s=5.0
    )
    assert stats.kind == "return"
    assert stats.repeats_run == 2
    result = handle.call("profile_mod", "read_gen_stats", (), {}, 1, 5.0)
    assert result.kind == "return"
    assert result.value_nf[2] == "5000:5"


def test_profile_guard_blocks_io_in_each_phase(pool: WorkerPool, tmp_path: Path):
    handle = pool.old
    for which in (1, 2, 3, 4):
        out = tmp_path / f"phase_{which}.txt"
        assert handle.call("profile_mod", "reset_io", (), {}, 1, 5.0).kind == "return"
        stats = handle.profile(
            "profile_mod",
            "io_on_call",
            (str(out), which),
            {},
            1,
            10.0,
            repeats=2,
            budget_s=5.0,
        )
        assert stats.kind == "io"
        assert stats.io_event == "open"
        assert stats.opcodes == 0
        assert not out.exists()


def test_profile_generator_close_stays_guarded(pool: WorkerPool, tmp_path: Path):
    out = tmp_path / "gen_profile_leak.txt"
    stats = pool.old.profile(
        "profile_mod", "gen_write_on_close", (str(out),), {}, 1, 10.0
    )
    assert stats.kind == "io"
    assert stats.io_event == "open"
    assert stats.opcodes == 0
    assert not out.exists()


def test_profile_raise_reports_exc_type(pool: WorkerPool):
    stats = pool.old.profile("profile_mod", "boom", (3,), {}, 1, 5.0)
    assert stats.kind == "raise"
    assert stats.exc_type == "builtins.ValueError"
    assert stats.repeats_run == 0
    assert stats.opcodes == 0


def test_profile_fresh_args_and_seed_each_invocation(pool: WorkerPool):
    handle = pool.old
    assert handle.call("profile_mod", "reset_seen", (), {}, 1, 5.0).kind == "return"
    stats = handle.profile(
        "profile_mod", "record_state", ([],), {}, 42, 10.0, repeats=2, budget_s=5.0
    )
    assert stats.kind == "return"
    assert stats.repeats_run == 2
    seen = handle.call("profile_mod", "read_seen", (), {}, 1, 5.0)
    assert seen.kind == "return"
    entries = seen.value_nf[2]
    assert len(entries) == 5
    lengths = [entry[2][0][2] for entry in entries]
    draws = [entry[2][1][2] for entry in entries]
    assert lengths == [1, 1, 1, 1, 1]
    assert len(set(draws)) == 1


def test_profile_budget_stops_repeats_early(pool: WorkerPool):
    stats = pool.old.profile(
        "profile_mod", "slow_sum", (100000,), {}, 1, 10.0, repeats=50, budget_s=0.001
    )
    assert stats.kind == "return"
    assert 1 <= stats.repeats_run < 50


def test_profile_opcodes_positive_for_pure_python(pool: WorkerPool):
    stats = pool.old.profile(
        "profile_mod", "op_linear", (50,), {}, 1, 10.0, repeats=1, budget_s=5.0
    )
    assert stats.kind == "return"
    assert isinstance(stats.opcodes, int)
    assert stats.opcodes > 0


def test_profile_opcodes_scale_quadratic_vs_linear(pool: WorkerPool):
    handle = pool.old
    q40 = handle.profile(
        "profile_mod", "op_quadratic", (40,), {}, 1, 10.0, repeats=1, budget_s=5.0
    )
    q80 = handle.profile(
        "profile_mod", "op_quadratic", (80,), {}, 1, 10.0, repeats=1, budget_s=5.0
    )
    l100 = handle.profile(
        "profile_mod", "op_linear", (100,), {}, 1, 10.0, repeats=1, budget_s=5.0
    )
    l200 = handle.profile(
        "profile_mod", "op_linear", (200,), {}, 1, 10.0, repeats=1, budget_s=5.0
    )
    assert q40.kind == q80.kind == l100.kind == l200.kind == "return"
    quad_ratio = q80.opcodes / q40.opcodes
    linear_ratio = l200.opcodes / l100.opcodes
    assert 3.0 < quad_ratio < 5.0
    assert 1.6 < linear_ratio < 2.4
    assert q80.opcodes > l200.opcodes * 10


def test_profile_opcodes_identical_across_runs_processes_and_hash_seeds(
    pool: WorkerPool, repo: Path
):
    handle = pool.old
    q1 = handle.profile(
        "profile_mod", "op_quadratic", (40,), {}, 1, 10.0, repeats=1, budget_s=5.0
    )
    q2 = handle.profile(
        "profile_mod", "op_quadratic", (40,), {}, 1, 10.0, repeats=1, budget_s=5.0
    )
    s1 = handle.profile(
        "profile_mod", "op_set_sum", (200,), {}, 9, 10.0, repeats=1, budget_s=5.0
    )
    s2 = handle.profile(
        "profile_mod", "op_set_sum", (200,), {}, 9, 10.0, repeats=1, budget_s=5.0
    )
    assert q1.kind == q2.kind == s1.kind == s2.kind == "return"
    assert q1.opcodes == q2.opcodes > 0
    assert s1.opcodes == s2.opcodes > 0
    other = WorkerHandle(repo, side="new", hash_seed="99")
    other.start()
    try:
        q3 = other.profile(
            "profile_mod", "op_quadratic", (40,), {}, 1, 10.0, repeats=1, budget_s=5.0
        )
        s3 = other.profile(
            "profile_mod", "op_set_sum", (200,), {}, 9, 10.0, repeats=1, budget_s=5.0
        )
    finally:
        other.close()
    assert q3.kind == s3.kind == "return"
    assert q3.opcodes == q1.opcodes
    assert s3.opcodes == s1.opcodes


def test_profile_opcodes_independent_of_repeats(pool: WorkerPool):
    a = pool.old.profile(
        "profile_mod", "op_linear", (100,), {}, 1, 10.0, repeats=1, budget_s=5.0
    )
    b = pool.old.profile(
        "profile_mod", "op_linear", (100,), {}, 1, 10.0, repeats=3, budget_s=5.0
    )
    assert a.repeats_run == 1
    assert b.repeats_run == 3
    assert a.opcodes == b.opcodes > 0


def test_profile_opcodes_generator(pool: WorkerPool):
    stats = pool.old.profile(
        "profile_mod", "op_gen", (200,), {}, 1, 10.0, repeats=1, budget_s=5.0
    )
    assert stats.kind == "return"
    assert stats.opcodes > 0


def test_profile_opcodes_leave_no_trace_hooks(pool: WorkerPool, tmp_path: Path):
    handle = pool.old
    ok = handle.profile(
        "profile_mod", "op_linear", (20,), {}, 1, 10.0, repeats=1, budget_s=5.0
    )
    assert ok.kind == "return"
    assert ok.opcodes > 0
    assert handle.call("profile_mod", "hook_state", (), {}, 1, 5.0).value_nf[2] == "True:True"
    raised = handle.profile(
        "profile_mod", "boom", (1,), {}, 1, 10.0, repeats=1, budget_s=5.0
    )
    assert raised.kind == "raise"
    assert raised.opcodes == 0
    assert handle.call("profile_mod", "hook_state", (), {}, 1, 5.0).value_nf[2] == "True:True"
    out = tmp_path / "op_io.txt"
    assert handle.call("profile_mod", "reset_io", (), {}, 1, 5.0).kind == "return"
    io_stats = handle.profile(
        "profile_mod", "io_on_call", (str(out), 3), {}, 1, 10.0, repeats=1, budget_s=5.0
    )
    assert io_stats.kind == "io"
    assert io_stats.io_event == "open"
    assert io_stats.opcodes == 0
    assert not out.exists()
    assert handle.call("profile_mod", "hook_state", (), {}, 1, 5.0).value_nf[2] == "True:True"
    gen = handle.profile(
        "profile_mod", "op_gen", (50,), {}, 1, 10.0, repeats=1, budget_s=5.0
    )
    assert gen.kind == "return"
    assert gen.opcodes > 0
    assert handle.call("profile_mod", "hook_state", (), {}, 1, 5.0).value_nf[2] == "True:True"


def test_profile_cpu_timing_has_no_trace_hooks(pool: WorkerPool):
    handle = pool.old
    assert handle.call("profile_mod", "reset_trace_flags", (), {}, 1, 5.0).kind == "return"
    stats = handle.profile(
        "profile_mod", "record_hook_flags", (1,), {}, 1, 10.0, repeats=3, budget_s=5.0
    )
    assert stats.kind == "return"
    assert stats.repeats_run == 3
    flags = handle.call("profile_mod", "read_trace_flags", (), {}, 1, 5.0)
    assert flags.kind == "return"
    assert flags.value_nf[2] == "110111"


def test_profile_sources_have_no_banned_words():
    words = ["equiv" + "alent", "prov" + "en", "veri" + "fied", "guaran" + "teed"]
    root = Path(__file__).resolve().parent.parent
    for name in ("worker.py", "pool.py"):
        text = (root / "seam_diff" / name).read_text(encoding="utf-8").lower()
        assert not any(word in text for word in words)

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import psutil
import pytest

from seam_diff.model import Span, UnreachedBranch
from seam_diff.normalize import normalize
from seam_diff.pool import ProfileStats, WorkerError, WorkerHandle, WorkerPool
from seam_diff.protocol import write_frame

REPO_ROOT = Path(__file__).resolve().parent.parent

COVMOD_SRC = textwrap.dedent(
    """\
    def f(x):
        if x > 0:
            return 1
        return 0
    """
)

NOBRANCH_SRC = textwrap.dedent(
    """\
    def g(x):
        return x + 1
    """
)

TARGET_SRC = textwrap.dedent(
    """\
    def trivial(x):
        return x


    def spin():
        while True:
            pass


    def die():
        import os
        os._exit(5)


    def build_rows(n):
        return [{"i": i, "s": str(i)} for i in range(n)]
    """
)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    root.mkdir()
    (root / "covmod.py").write_text(COVMOD_SRC, encoding="utf-8")
    (root / "nobranch.py").write_text(NOBRANCH_SRC, encoding="utf-8")
    (root / "target.py").write_text(TARGET_SRC, encoding="utf-8")
    return root


def _wait_gone(pids: list[int], timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(psutil.pid_exists(pid) for pid in pids):
            return True
        time.sleep(0.05)
    return not any(psutil.pid_exists(pid) for pid in pids)


def test_coverage_branch_pct_and_unreached(repo: Path):
    with WorkerPool(repo, repo) as pool:
        handle = pool.old
        assert handle.load("covmod", "f").ok
        handle.cov_start("covmod")
        obs = handle.call("covmod", "f", (1,), {}, 1, 5.0)
        assert obs.kind == "return"
        stats = handle.cov_stop("covmod", Span(1, 4))
        assert stats.branch_pct == 50.0
        assert stats.arcs_total == 2
        assert stats.arcs_hit == 1
        assert stats.unreached == (UnreachedBranch(2, "if x > 0:"),)

        handle.cov_start("covmod")
        assert handle.call("covmod", "f", (1,), {}, 1, 5.0).value_nf == normalize(1)
        assert handle.call("covmod", "f", (-1,), {}, 1, 5.0).value_nf == normalize(0)
        stats2 = handle.cov_stop("covmod", Span(1, 4))
        assert stats2.branch_pct == 100.0
        assert stats2.arcs_total == 2
        assert stats2.arcs_hit == 2
        assert stats2.unreached == ()


def test_coverage_without_branches(repo: Path):
    with WorkerPool(repo, repo) as pool:
        handle = pool.old
        assert handle.load("nobranch", "g").ok
        handle.cov_start("nobranch")
        stats = handle.cov_stop("nobranch", Span(1, 2))
        assert stats.arcs_total == 0
        assert stats.branch_pct == 0.0
        assert stats.unreached == ()

        handle.cov_start("nobranch")
        assert handle.call("nobranch", "g", (1,), {}, 1, 5.0).value_nf == normalize(2)
        stats2 = handle.cov_stop("nobranch", Span(1, 2))
        assert stats2.arcs_total == 0
        assert stats2.branch_pct == 100.0
        assert stats2.unreached == ()


def test_non_call_failures_raise_worker_error(repo: Path):
    with WorkerPool(repo, repo) as pool:
        with pytest.raises(WorkerError):
            pool.old.cov_stop("covmod", Span(1, 4))
        with pytest.raises(WorkerError):
            pool.old.cov_start("module_that_does_not_exist_xyz")


def test_pool_leaves_no_orphans(repo: Path):
    with WorkerPool(repo, repo) as pool:
        pids = pool.all_pids()
        assert len(pids) == 3
        for pid in pids:
            assert psutil.pid_exists(pid)
    assert _wait_gone(pool.all_pids(), 3.0)


def test_restarted_worker_pid_is_tracked(repo: Path):
    with WorkerPool(repo, repo) as pool:
        handle = pool.old
        assert handle.load("target", "spin").ok
        first_pid = handle.pids[0]
        obs = handle.call("target", "spin", (), {}, 1, timeout_s=0.5)
        assert obs.kind == "timeout"
        assert len(handle.pids) == 2
        assert handle.pids[0] == first_pid
        assert handle.pids[1] != first_pid
        assert first_pid in pool.all_pids()
        assert handle.pids[1] in pool.all_pids()
        tracked = pool.all_pids()
    assert _wait_gone(tracked, 3.0)


def test_close_is_idempotent(repo: Path):
    handle = WorkerHandle(repo, side="old", hash_seed="1")
    handle.start()
    pid = handle.pids[0]
    handle.close()
    handle.close()
    assert _wait_gone([pid], 3.0)


def test_parent_death_stops_worker(repo: Path, tmp_path: Path):
    script = tmp_path / "child_holder.py"
    script.write_text(
        textwrap.dedent(
            f"""\
            import sys
            from pathlib import Path

            sys.path.insert(0, {str(REPO_ROOT)!r})
            from seam_diff.pool import WorkerHandle

            handle = WorkerHandle(Path({str(repo)!r}), side="old", hash_seed="1")
            handle.start()
            handle.load("target", "spin")
            print(handle.pids[0], flush=True)
            handle.call("target", "spin", (), {{}}, 1, 60.0)
            """
        ),
        encoding="utf-8",
    )
    child = subprocess.Popen(
        [sys.executable, "-u", str(script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(repo),
    )
    worker_pid: int | None = None
    try:
        assert child.stdout is not None
        line = child.stdout.readline().decode("utf-8", "replace").strip()
        assert line, child.stderr.read().decode("utf-8", "replace") if child.stderr else ""
        worker_pid = int(line)
        assert psutil.pid_exists(worker_pid)
        time.sleep(0.3)
        child.kill()
        child.wait(timeout=5.0)
        assert _wait_gone([worker_pid], 3.0)
    finally:
        try:
            child.kill()
        except Exception:
            pass
        if worker_pid is not None and psutil.pid_exists(worker_pid):
            try:
                psutil.Process(worker_pid).kill()
            except Exception:
                pass


def test_atexit_closes_live_handle(repo: Path, tmp_path: Path):
    script = tmp_path / "child_exit.py"
    script.write_text(
        textwrap.dedent(
            f"""\
            import sys
            import threading
            import time
            from pathlib import Path

            sys.path.insert(0, {str(REPO_ROOT)!r})
            from seam_diff.pool import WorkerHandle

            handle = WorkerHandle(Path({str(repo)!r}), side="old", hash_seed="1")
            handle.start()
            handle.load("target", "spin")
            print(handle.pids[0], flush=True)


            def busy():
                try:
                    handle.call("target", "spin", (), {{}}, 1, 60.0)
                except BaseException:
                    pass


            threading.Thread(target=busy, daemon=True).start()
            time.sleep(0.3)
            """
        ),
        encoding="utf-8",
    )
    child = subprocess.Popen(
        [sys.executable, "-u", str(script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(repo),
    )
    worker_pid: int | None = None
    try:
        assert child.stdout is not None
        line = child.stdout.readline().decode("utf-8", "replace").strip()
        assert line, child.stderr.read().decode("utf-8", "replace") if child.stderr else ""
        worker_pid = int(line)
        started = time.monotonic()
        child.wait(timeout=10.0)
        elapsed = time.monotonic() - started
        assert elapsed >= 1.0
        assert _wait_gone([worker_pid], 3.0)
    finally:
        try:
            child.kill()
        except Exception:
            pass
        if worker_pid is not None and psutil.pid_exists(worker_pid):
            try:
                psutil.Process(worker_pid).kill()
            except Exception:
                pass


def test_cov_start_survives_timeout_restart(repo: Path):
    with WorkerPool(repo, repo) as pool:
        handle = pool.old
        assert handle.load("target", "spin").ok
        assert handle.load("covmod", "f").ok
        handle.cov_start("covmod")
        obs = handle.call("target", "spin", (), {}, 1, timeout_s=0.5)
        assert obs.kind == "timeout"
        obs2 = handle.call("covmod", "f", (1,), {}, 1, 5.0)
        assert obs2.kind == "return"
        assert obs2.value_nf == normalize(1)
        stats = handle.cov_stop("covmod", Span(1, 4))
        assert stats.arcs_total == 2
        assert stats.arcs_hit == 1
        assert stats.branch_pct == 50.0
        assert stats.unreached == (UnreachedBranch(2, "if x > 0:"),)


def test_enter_closes_all_handles_when_start_fails(repo: Path):
    pool = WorkerPool(repo, repo)
    orig_start = pool.new.start

    def failing_start():
        orig_start()
        raise RuntimeError("start failed after spawn")

    pool.new.start = failing_start
    try:
        with pytest.raises(RuntimeError):
            pool.__enter__()
        pids = pool.all_pids()
        assert len(pids) >= 2
        assert _wait_gone(pids, 3.0)
    finally:
        for handle in (pool.old, pool.new, pool.old2):
            try:
                handle.close()
            except BaseException:
                pass
        for pid in pool.all_pids():
            if psutil.pid_exists(pid):
                try:
                    psutil.Process(pid).kill()
                except Exception:
                    pass


def test_start_failure_kills_spawned_process(repo: Path):
    handle = WorkerHandle(repo, side="old", hash_seed="1")

    def boom(*args, **kwargs):
        raise RuntimeError("hello failed")

    handle._request = boom
    try:
        with pytest.raises(RuntimeError):
            handle.start()
        assert len(handle.pids) == 1
        assert _wait_gone([handle.pids[0]], 3.0)
    finally:
        try:
            handle.close()
        except BaseException:
            pass
        for pid in handle.pids:
            if psutil.pid_exists(pid):
                try:
                    psutil.Process(pid).kill()
                except Exception:
                    pass


def test_restart_kills_new_process_when_replay_fails(repo: Path):
    (repo / "flaky.py").write_text(
        textwrap.dedent(
            """\
            import os

            if os.path.exists(os.path.join(os.path.dirname(__file__), "fail_flag")):
                raise RuntimeError("replay boom")


            def f():
                return 1
            """
        ),
        encoding="utf-8",
    )
    handle = WorkerHandle(repo, side="old", hash_seed="1")
    try:
        handle.start()
        assert handle.load("target", "spin").ok
        assert handle.load("flaky", "f").ok
        (repo / "fail_flag").write_text("x", encoding="utf-8")
        with pytest.raises(WorkerError):
            handle.call("target", "spin", (), {}, 1, timeout_s=0.5)
        assert len(handle.pids) == 2
        assert _wait_gone([handle.pids[-1]], 3.0)
    finally:
        try:
            handle.close()
        except BaseException:
            pass
        for pid in handle.pids:
            if psutil.pid_exists(pid):
                try:
                    psutil.Process(pid).kill()
                except Exception:
                    pass


def test_close_kills_busy_worker_when_wait_interrupted(repo: Path):
    handle = WorkerHandle(repo, side="old", hash_seed="1")
    handle.start()
    pid = handle.pids[0]
    try:
        assert handle.load("target", "spin").ok
        proc = handle._proc
        assert proc is not None and proc.stdin is not None
        write_frame(
            proc.stdin,
            {
                "op": "call",
                "module": "target",
                "qualname": "spin",
                "args": (),
                "kwargs": {},
                "seed": 1,
            },
        )
        time.sleep(0.3)
        real_wait = proc.wait
        calls = {"n": 0}

        def flaky_wait(timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise KeyboardInterrupt()
            return real_wait(timeout=timeout)

        proc.wait = flaky_wait
        handle.close()
        assert _wait_gone([pid], 3.0)
    finally:
        try:
            handle.close()
        except BaseException:
            pass
        if psutil.pid_exists(pid):
            try:
                psutil.Process(pid).kill()
            except Exception:
                pass


def test_exit_closes_all_handles_even_if_one_raises(repo: Path):
    pool = WorkerPool(repo, repo)
    pool.__enter__()
    pids = pool.all_pids()
    orig_close = pool.old.close

    def raising_close():
        orig_close()
        raise KeyboardInterrupt()

    pool.old.close = raising_close
    try:
        with pytest.raises(KeyboardInterrupt):
            pool.__exit__(None, None, None)
        assert _wait_gone(pids, 3.0)
    finally:
        pool.old.close = orig_close
        for handle in (pool.old, pool.new, pool.old2):
            try:
                handle.close()
            except BaseException:
                pass
        for pid in pids:
            if psutil.pid_exists(pid):
                try:
                    psutil.Process(pid).kill()
                except Exception:
                    pass


def test_1000_sequential_calls_speed(repo: Path):
    handle = WorkerHandle(repo, side="old", hash_seed="1")
    handle.start()
    try:
        assert handle.load("target", "trivial").ok
        start = time.perf_counter()
        for i in range(1000):
            obs = handle.call("target", "trivial", (i,), {}, i, 5.0)
            assert obs.kind == "return"
            assert obs.value_nf == normalize(i)
        elapsed = time.perf_counter() - start
    finally:
        handle.close()
    print(f"1000 sequential calls: {elapsed:.3f}s")
    assert elapsed < 3.0


def test_profile_stats_defaults():
    stats = ProfileStats(kind="timeout")
    assert stats.peak_mem_bytes == 0
    assert stats.current_mem_bytes == 0
    assert stats.cpu_median_us == 0.0
    assert stats.cpu_min_us == 0.0
    assert stats.cpu_max_us == 0.0
    assert stats.cpu_iqr_us == 0.0
    assert stats.repeats_run == 0
    assert stats.opcodes == 0
    assert stats.clock == ""
    assert stats.io_event is None
    assert stats.exc_type is None


def test_profile_stats_accepts_legacy_reply_without_opcodes():
    legacy = {
        "kind": "return",
        "peak_mem_bytes": 128,
        "current_mem_bytes": 64,
        "cpu_median_us": 1.5,
        "cpu_min_us": 1.0,
        "cpu_max_us": 2.0,
        "cpu_iqr_us": 0.5,
        "repeats_run": 2,
        "clock": "perf_counter_ns",
        "io_event": None,
        "exc_type": None,
    }
    stats = ProfileStats(**legacy)
    assert stats.opcodes == 0
    assert stats.peak_mem_bytes == 128
    assert stats.repeats_run == 2


def test_profile_timeout_restarts_and_replays_loads(repo: Path):
    with WorkerPool(repo, repo) as pool:
        handle = pool.old
        assert handle.load("target", "spin").ok
        assert handle.load("target", "trivial").ok
        assert handle.load("covmod", "f").ok
        handle.cov_start("covmod")
        before = list(handle.pids)
        stats = handle.profile("target", "spin", (), {}, 1, timeout_s=0.5)
        assert stats.kind == "timeout"
        assert len(handle.pids) > len(before)
        obs = handle.call("covmod", "f", (1,), {}, 1, 5.0)
        assert obs.kind == "return"
        assert obs.value_nf == normalize(1)
        cov = handle.cov_stop("covmod", Span(1, 4))
        assert cov.arcs_total == 2
        assert cov.arcs_hit == 1
        obs2 = handle.call("target", "trivial", (5,), {}, 1, 5.0)
        assert obs2.kind == "return"
        assert obs2.value_nf == normalize(5)


def test_profile_crash_restarts_and_replays_loads(repo: Path):
    with WorkerPool(repo, repo) as pool:
        handle = pool.old
        assert handle.load("target", "die").ok
        assert handle.load("target", "trivial").ok
        before = list(handle.pids)
        stats = handle.profile("target", "die", (), {}, 1, timeout_s=5.0)
        assert stats.kind == "crash"
        assert len(handle.pids) > len(before)
        obs = handle.call("target", "trivial", (7,), {}, 1, 5.0)
        assert obs.kind == "return"
        assert obs.value_nf == normalize(7)


def test_profile_unknown_function_raises_worker_error(repo: Path):
    with WorkerPool(repo, repo) as pool:
        with pytest.raises(WorkerError):
            pool.old.profile("target", "missing_fn", (), {}, 1, 5.0)


def test_profile_peak_memory_identical_across_processes(repo: Path):
    def run_once(side: str, hash_seed: str):
        handle = WorkerHandle(repo, side=side, hash_seed=hash_seed)
        handle.start()
        try:
            first = handle.profile(
                "target", "build_rows", (150,), {}, 7, 10.0, repeats=2, budget_s=5.0
            )
            second = handle.profile(
                "target", "build_rows", (150,), {}, 7, 10.0, repeats=2, budget_s=5.0
            )
            return first, second
        finally:
            handle.close()

    a1, a2 = run_once("old", "1")
    b1, b2 = run_once("new", "2")
    assert a1.kind == a2.kind == b1.kind == b2.kind == "return"
    assert a1.peak_mem_bytes > 0
    assert a1.peak_mem_bytes == a2.peak_mem_bytes
    assert a1.peak_mem_bytes == b1.peak_mem_bytes == b2.peak_mem_bytes
    assert a1.repeats_run == 2
    assert a1.clock == ("perf_counter_ns" if os.name == "nt" else "process_time_ns")


def test_profile_opcodes_identical_across_worker_processes(repo: Path):
    def run_once(side: str, hash_seed: str):
        handle = WorkerHandle(repo, side=side, hash_seed=hash_seed)
        handle.start()
        try:
            first = handle.profile(
                "target", "build_rows", (80,), {}, 7, 10.0, repeats=2, budget_s=5.0
            )
            second = handle.profile(
                "target", "build_rows", (80,), {}, 7, 10.0, repeats=2, budget_s=5.0
            )
            return first, second
        finally:
            handle.close()

    a1, a2 = run_once("old", "1")
    b1, b2 = run_once("new", "99")
    assert a1.kind == a2.kind == b1.kind == b2.kind == "return"
    assert isinstance(a1.opcodes, int)
    assert a1.opcodes > 0
    assert a1.opcodes == a2.opcodes == b1.opcodes == b2.opcodes

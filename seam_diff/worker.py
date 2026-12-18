"""Worker subprocess for Seam.

Run as: python -u seam_diff/worker.py --root <dir> --parent-pid <pid>
Loads seam_diff/normalize.py and seam_diff/protocol.py by file path under private module names and
imports nothing else from the seam_diff package. See docs/CONTRACTS.md section 4.
"""
from __future__ import annotations

import argparse
import copy
import gc
import importlib
import importlib.util
import itertools
import math
import os
import random
import statistics
import sys
import threading
import time
import tracemalloc
import types
from pathlib import Path
from typing import Any

_guard_active = False
_guard_event: str | None = None
_normalize: Any = None
_sandbox: Any = None
_applied_sandbox: list[str] = []
_cov: Any = None
_cov_file: str | None = None
_orig_stdout: Any = None
_orig_stdin: Any = None
_tracemalloc_idle = threading.Event()
_tracemalloc_idle.set()


class _IOBlocked(BaseException):
    pass


_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_BLOCKED_EXACT = {
    "subprocess.Popen",
    "os.system",
    "os.posix_spawn",
    "os.startfile",
    "os.remove",
    "os.unlink",
    "os.rename",
    "os.rmdir",
    "os.mkdir",
    "os.truncate",
    "os.link",
    "os.symlink",
    "os.chmod",
    "os.chown",
    "os.utime",
    "os.mkfifo",
    "os.mknod",
    "os.fork",
    "os.forkpty",
    "_winapi.CreateProcess",
    "sqlite3.connect",
}
_BLOCKED_PREFIXES = ("socket.", "os.exec", "os.spawn", "shutil.")


def _block(event: str) -> None:
    global _guard_event
    if _guard_event is None:
        _guard_event = event
    raise _IOBlocked(event)


def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if not _guard_active:
        return
    if event == "open":
        mode = args[1] if len(args) > 1 else None
        flags = args[2] if len(args) > 2 else None
        if isinstance(mode, str) and any(ch in mode for ch in "wax+"):
            _block(event)
        if isinstance(flags, int) and (flags & _WRITE_FLAGS):
            _block(event)
        return
    if event in _BLOCKED_EXACT or event.startswith(_BLOCKED_PREFIXES):
        _block(event)


def _typename(value: Any) -> str:
    t = type(value)
    return f"{t.__module__}.{t.__qualname__}"


def _safe_str(value: Any) -> str:
    try:
        return str(value)
    except KeyboardInterrupt:
        raise
    except BaseException:
        try:
            name = type(value).__name__
        except BaseException:
            name = "?"
        return f"<unprintable {name}>"


def _safe_repr(value: Any) -> str:
    try:
        return repr(value)
    except KeyboardInterrupt:
        raise
    except BaseException:
        try:
            name = type(value).__name__
        except BaseException:
            name = "?"
        return f"<unreprable {name}>"


def _normalize_value(value: Any) -> Any:
    try:
        return _normalize.normalize(value)
    except KeyboardInterrupt:
        raise
    except BaseException as exc:
        try:
            typename = _typename(value)
        except BaseException:
            typename = "?"
        try:
            detail = type(exc).__name__
        except BaseException:
            detail = "?"
        return ("opaque", typename, f"<normalize failed: {detail}>")


def _gc_runs() -> tuple[int, ...]:
    return tuple(g["collections"] for g in gc.get_stats())


def _exc_detail(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {_safe_str(exc)}"[:1000]


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="seam-worker")
    parser.add_argument("--root", required=True)
    parser.add_argument("--parent-pid", type=int, required=True)
    parser.add_argument("--no-sandbox", action="store_true", default=False)
    parser.add_argument("--mem-limit-mb", type=int, default=1024)
    return parser.parse_args(argv)


def _setup_streams() -> tuple[Any, Any]:
    global _orig_stdout, _orig_stdin
    out_fd = os.dup(1)
    in_fd = os.dup(0)
    os.dup2(2, 1)
    devnull_fd = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull_fd, 0)
    os.close(devnull_fd)
    _orig_stdout = sys.stdout
    _orig_stdin = sys.stdin
    sys.stdout = sys.stderr
    sys.__stdout__ = sys.stderr
    sys.stdin = open(os.devnull, "r", encoding="utf-8")
    sys.__stdin__ = sys.stdin
    proto_out = os.fdopen(out_fd, "wb")
    proto_in = os.fdopen(in_fd, "rb")
    return proto_in, proto_out


def _fix_sys_path(root: Path) -> None:
    here = Path(__file__).resolve().parent
    here_norm = os.path.normcase(str(here))
    cleaned: list[str] = []
    for entry in sys.path:
        try:
            if entry and os.path.normcase(str(Path(entry).resolve())) == here_norm:
                continue
        except (OSError, ValueError):
            pass
        cleaned.append(entry)
    sys.path[:] = cleaned
    src = root / "src"
    if src.is_dir():
        sys.path.insert(0, str(src))
    sys.path.insert(0, str(root))


def _load_private(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _start_watchdog(parent_pid: int) -> None:
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        synchronize = 0x00100000
        wait_object_0 = 0x0
        wait_timeout = 0x102
        wait_infinite = 0xFFFFFFFF
        handle = kernel32.OpenProcess(synchronize, 0, parent_pid)
        if not handle:
            os._exit(3)

        def loop() -> None:
            while True:
                try:
                    result = kernel32.WaitForSingleObject(handle, wait_infinite)
                except Exception:
                    time.sleep(0.5)
                    continue
                if result == wait_object_0:
                    os._exit(3)
                if result != wait_timeout:
                    os._exit(3)
    else:

        def loop() -> None:
            while True:
                time.sleep(0.5)
                if not _tracemalloc_idle.is_set():
                    continue
                try:
                    if os.getppid() != parent_pid:
                        os._exit(3)
                except Exception:
                    pass

    thread = threading.Thread(target=loop, name="seam-parent-watchdog", daemon=True)
    thread.start()


def _resolve(module: str, qualname: str) -> Any:
    mod = sys.modules.get(module)
    if mod is None:
        mod = importlib.import_module(module)
    obj: Any = mod
    for part in qualname.split("."):
        obj = getattr(obj, part)
    return obj


def _op_hello(req: dict[str, Any]) -> dict[str, Any]:
    try:
        layers = list(
            _sandbox.detect_active_layers(include_audit=True, applied=_applied_sandbox)
        )
    except BaseException:
        layers = [str(name) for name in _applied_sandbox]
        if "audit_hook" not in layers:
            layers.append("audit_hook")
    return {
        "ok": True,
        "pid": os.getpid(),
        "python": sys.version.split()[0],
        "sandbox": layers,
    }


def _op_load(req: dict[str, Any]) -> dict[str, Any]:
    module = req["module"]
    qualname = req["qualname"]
    try:
        mod = importlib.import_module(module)
    except KeyboardInterrupt:
        raise
    except BaseException as exc:
        return {"ok": False, "error": "import_failed", "detail": _exc_detail(exc)}
    try:
        obj: Any = mod
        for part in qualname.split("."):
            obj = getattr(obj, part)
    except KeyboardInterrupt:
        raise
    except BaseException as exc:
        return {"ok": False, "error": "not_found", "detail": _exc_detail(exc)}
    return {"ok": True}


def _op_call(req: dict[str, Any]) -> dict[str, Any]:
    global _guard_active, _guard_event
    module = req["module"]
    qualname = req["qualname"]
    try:
        target = _resolve(module, qualname)
    except KeyboardInterrupt:
        raise
    except BaseException as exc:
        return {"ok": False, "error": "not_found", "detail": _exc_detail(exc)}
    args = copy.deepcopy(tuple(req.get("args", ())))
    kwargs = copy.deepcopy(dict(req.get("kwargs", {})))
    random.seed(req.get("seed", 0))
    _guard_event = None
    auto_collections = _gc_runs()
    _guard_active = True
    start = time.perf_counter()
    result: Any = None
    caught: BaseException | None = None
    raised = False
    value_nf: Any = None
    value_repr: str | None = None
    exc_type: str | None = None
    exc_msg: str | None = None
    mutated_nf: Any = None
    mutated_repr: str | None = None
    duration_ms = 0.0
    try:
        try:
            result = target(*args, **kwargs)
        except KeyboardInterrupt:
            raise
        except BaseException as exc:
            caught = exc
        raised = caught is not None
        try:
            if caught is not None:
                exc_type = _typename(caught)
                exc_msg = _safe_str(caught)[:500]
            else:
                value_nf = _normalize_value(result)
                value_repr = _safe_repr(result)[:2000]
            mutated_nf = _normalize_value((args, kwargs))
            mutated_repr = _safe_repr((args, kwargs))[:2000]
        except KeyboardInterrupt:
            raise
        except BaseException as exc:
            if mutated_nf is None:
                mutated_nf = ("opaque", "builtins.tuple", f"<normalize failed: {type(exc).__name__}>")
        duration_ms = (time.perf_counter() - start) * 1000.0
        if isinstance(result, types.GeneratorType):
            try:
                result.close()
            except BaseException:
                pass
        if caught is not None:
            try:
                caught.__traceback__ = None
            except BaseException:
                pass
        result = None
        caught = None
        args = ()
        kwargs = {}
        # Cyclic garbage the target left behind would run its finalizers at a later, unguarded
        # collection, so collect now. New garbage sits in generation 0 unless an automatic
        # collection ran during the call and promoted it; only then is a full pass needed.
        try:
            gc.collect() if _gc_runs() != auto_collections else gc.collect(0)
        except BaseException:
            pass
    finally:
        _guard_active = False
    io_event = _guard_event
    _guard_event = None
    kind = "io" if io_event is not None else ("raise" if raised else "return")
    obs = {
        "kind": kind,
        "value_nf": value_nf,
        "value_repr": value_repr,
        "exc_type": exc_type,
        "exc_msg": exc_msg,
        "mutated_nf": mutated_nf,
        "mutated_repr": mutated_repr,
        "io_event": io_event,
        "duration_ms": duration_ms,
    }
    return {"ok": True, "obs": obs}


_PROFILE_GEN_LIMIT = 1000


def _consume_generator(result: Any) -> None:
    if isinstance(result, types.GeneratorType):
        for _ in itertools.islice(result, _PROFILE_GEN_LIMIT):
            pass


def _profile_clock() -> tuple[str, Any]:
    if os.name == "nt":
        return "perf_counter_ns", time.perf_counter_ns
    return "process_time_ns", time.process_time_ns


def _profile_reply(
    kind: str,
    *,
    clock_name: str,
    peak_mem_bytes: int = 0,
    current_mem_bytes: int = 0,
    cpu_median_us: float = 0.0,
    cpu_min_us: float = 0.0,
    cpu_max_us: float = 0.0,
    cpu_iqr_us: float = 0.0,
    repeats_run: int = 0,
    opcodes: int = 0,
    io_event: str | None = None,
    exc_type: str | None = None,
) -> dict[str, Any]:
    return {
        "ok": True,
        "profile": {
            "kind": kind,
            "peak_mem_bytes": int(peak_mem_bytes),
            "current_mem_bytes": int(current_mem_bytes),
            "cpu_median_us": float(cpu_median_us),
            "cpu_min_us": float(cpu_min_us),
            "cpu_max_us": float(cpu_max_us),
            "cpu_iqr_us": float(cpu_iqr_us),
            "repeats_run": int(repeats_run),
            "opcodes": int(opcodes),
            "clock": clock_name,
            "io_event": io_event,
            "exc_type": exc_type,
        },
    }


def _op_profile(req: dict[str, Any]) -> dict[str, Any]:
    global _guard_active, _guard_event
    module = req["module"]
    qualname = req["qualname"]
    try:
        target = _resolve(module, qualname)
    except KeyboardInterrupt:
        raise
    except BaseException as exc:
        return {"ok": False, "error": "not_found", "detail": _exc_detail(exc)}
    raw_args = tuple(req.get("args", ()))
    raw_kwargs = dict(req.get("kwargs", {}))
    seed = int(req.get("seed", 0))
    raw_repeats = req.get("repeats", 5)
    if isinstance(raw_repeats, bool):
        repeats = 5
    else:
        try:
            repeats = int(raw_repeats)
        except (TypeError, ValueError):
            repeats = 5
    repeats = max(1, min(50, repeats))
    raw_budget = req.get("budget_s", 1.5)
    if isinstance(raw_budget, bool):
        budget_s = 1.5
    else:
        try:
            budget_s = float(raw_budget)
        except (TypeError, ValueError):
            budget_s = 1.5
    if not math.isfinite(budget_s) or budget_s <= 0:
        budget_s = 1.5
    clock_name, clock_fn = _profile_clock()

    # Step 1: warmup
    _guard_event = None
    warm_args = copy.deepcopy(raw_args)
    warm_kwargs = copy.deepcopy(raw_kwargs)
    random.seed(seed)
    result: Any = None
    caught: BaseException | None = None
    exc_type: str | None = None
    _guard_active = True
    try:
        try:
            result = target(*warm_args, **warm_kwargs)
            _consume_generator(result)
        except KeyboardInterrupt:
            raise
        except BaseException as exc:
            caught = exc
            exc_type = _typename(caught)
        finally:
            if isinstance(result, types.GeneratorType):
                try:
                    result.close()
                except BaseException:
                    pass
            if caught is not None:
                try:
                    caught.__traceback__ = None
                except BaseException:
                    pass
            result = None
            caught = None
            warm_args = ()
            warm_kwargs = {}
            try:
                gc.collect()
            except BaseException:
                pass
    finally:
        _guard_active = False
    io_event = _guard_event
    _guard_event = None
    if io_event is not None:
        return _profile_reply("io", clock_name=clock_name, io_event=io_event)
    if exc_type is not None:
        return _profile_reply("raise", clock_name=clock_name, exc_type=exc_type)

    # Step 2: peak memory
    _guard_event = None
    mem_args = copy.deepcopy(raw_args)
    mem_kwargs = copy.deepcopy(raw_kwargs)
    random.seed(seed)
    gc.collect()
    was_gc = gc.isenabled()
    gc.disable()
    _tracemalloc_idle.clear()
    tracemalloc.start()
    result = None
    caught = None
    exc_type = None
    current_mem_bytes = 0
    peak_mem_bytes = 0
    try:
        _guard_active = True
        tracemalloc.reset_peak()
        try:
            result = target(*mem_args, **mem_kwargs)
            _consume_generator(result)
        except KeyboardInterrupt:
            raise
        except BaseException as exc:
            caught = exc
            exc_type = _typename(caught)
        current_mem_bytes, peak_mem_bytes = tracemalloc.get_traced_memory()
    finally:
        if tracemalloc.is_tracing():
            tracemalloc.stop()
        _tracemalloc_idle.set()
        try:
            _guard_active = True
            if isinstance(result, types.GeneratorType):
                try:
                    result.close()
                except BaseException:
                    pass
            if caught is not None:
                try:
                    caught.__traceback__ = None
                except BaseException:
                    pass
            result = None
            caught = None
            mem_args = ()
            mem_kwargs = {}
            try:
                gc.collect()
            except BaseException:
                pass
        finally:
            _guard_active = False
            if was_gc:
                gc.enable()
    io_event = _guard_event
    _guard_event = None
    if io_event is not None:
        return _profile_reply(
            "io",
            clock_name=clock_name,
            peak_mem_bytes=peak_mem_bytes,
            current_mem_bytes=current_mem_bytes,
            io_event=io_event,
        )
    if exc_type is not None:
        return _profile_reply("raise", clock_name=clock_name, exc_type=exc_type)

    # Step 2.5: deterministic bytecode opcodes plus C call dispatches
    _guard_event = None
    op_args = copy.deepcopy(raw_args)
    op_kwargs = copy.deepcopy(raw_kwargs)
    random.seed(seed)
    op_py_opcodes = 0
    op_c_calls = 0

    def on_trace(frame: Any, event: str, arg: Any) -> Any:
        nonlocal op_py_opcodes
        if event == "opcode":
            op_py_opcodes += 1
        elif event == "call":
            frame.f_trace_lines = False
            frame.f_trace_opcodes = True
        return on_trace

    def on_profile(frame: Any, event: str, arg: Any) -> Any:
        nonlocal op_c_calls
        if event == "c_call":
            op_c_calls += 1
        return on_profile

    mon = getattr(sys, "monitoring", None)
    mon_tool_id: int | None = None
    if mon is not None:
        _worker_code = sys._getframe().f_code

        def on_instruction(code: Any, offset: int) -> None:
            nonlocal op_py_opcodes
            if code is not _worker_code:
                op_py_opcodes += 1

        for tid in (3, 4, 2, 1, 0, 5):
            if mon.get_tool(tid) is None:
                mon_tool_id = tid
                break

    result = None
    caught = None
    exc_type = None
    opcodes = 0
    gc.collect()
    was_gc = gc.isenabled()
    gc.disable()
    try:
        _guard_active = True
        try:
            try:
                if mon is not None and mon_tool_id is not None:
                    mon.use_tool_id(mon_tool_id, "seam_profile")
                    mon.register_callback(mon_tool_id, mon.events.INSTRUCTION, on_instruction)
                    mon.set_events(mon_tool_id, mon.events.INSTRUCTION)
                else:
                    sys.settrace(on_trace)
                sys.setprofile(on_profile)
                result = target(*op_args, **op_kwargs)
                if type(result) is types.GeneratorType:
                    for _ in itertools.islice(result, _PROFILE_GEN_LIMIT):
                        pass
            except KeyboardInterrupt:
                raise
            except BaseException as exc:
                caught = exc
                exc_type = _typename(caught)
        finally:
            sys.setprofile(None)
            if mon is not None and mon_tool_id is not None:
                try:
                    mon.set_events(mon_tool_id, 0)
                finally:
                    try:
                        mon.register_callback(mon_tool_id, mon.events.INSTRUCTION, None)
                    finally:
                        mon.free_tool_id(mon_tool_id)
            else:
                sys.settrace(None)
            opcodes = op_py_opcodes + op_c_calls
            if isinstance(result, types.GeneratorType):
                try:
                    result.close()
                except BaseException:
                    pass
            if caught is not None:
                try:
                    caught.__traceback__ = None
                except BaseException:
                    pass
            result = None
            caught = None
            op_args = ()
            op_kwargs = {}
            try:
                gc.collect()
            except BaseException:
                pass
    finally:
        _guard_active = False
        if was_gc:
            gc.enable()
    io_event = _guard_event
    _guard_event = None
    if io_event is not None:
        return _profile_reply(
            "io",
            clock_name=clock_name,
            peak_mem_bytes=peak_mem_bytes,
            current_mem_bytes=current_mem_bytes,
            io_event=io_event,
            opcodes=0,
        )
    if exc_type is not None:
        return _profile_reply(
            "raise",
            clock_name=clock_name,
            peak_mem_bytes=peak_mem_bytes,
            current_mem_bytes=current_mem_bytes,
            exc_type=exc_type,
            opcodes=0,
        )

    # Step 3: CPU timing with tracemalloc off
    op_start = time.perf_counter()
    dts: list[int] = []
    repeats_run = 0
    for _ in range(repeats):
        _guard_event = None
        cpu_args = copy.deepcopy(raw_args)
        cpu_kwargs = copy.deepcopy(raw_kwargs)
        random.seed(seed)
        result = None
        caught = None
        exc_type = None
        t0 = 0
        t1 = 0
        _guard_active = True
        try:
            try:
                t0 = clock_fn()
                result = target(*cpu_args, **cpu_kwargs)
                _consume_generator(result)
                t1 = clock_fn()
            except KeyboardInterrupt:
                raise
            except BaseException as exc:
                caught = exc
                exc_type = _typename(caught)
            finally:
                if isinstance(result, types.GeneratorType):
                    try:
                        result.close()
                    except BaseException:
                        pass
                if caught is not None:
                    try:
                        caught.__traceback__ = None
                    except BaseException:
                        pass
                result = None
                caught = None
                cpu_args = ()
                cpu_kwargs = {}
                try:
                    gc.collect()
                except BaseException:
                    pass
        finally:
            _guard_active = False
        io_event = _guard_event
        _guard_event = None
        if io_event is not None:
            return _profile_reply("io", clock_name=clock_name, io_event=io_event)
        if exc_type is not None:
            return _profile_reply("raise", clock_name=clock_name, exc_type=exc_type)
        dts.append(t1 - t0)
        repeats_run += 1
        if time.perf_counter() - op_start >= budget_s:
            break

    samples_us = [dt / 1000.0 for dt in dts]
    cpu_median_us = statistics.median(samples_us)
    cpu_min_us = min(samples_us)
    cpu_max_us = max(samples_us)
    if len(samples_us) >= 4:
        q = statistics.quantiles(samples_us, n=4)
        cpu_iqr_us = q[2] - q[0]
    else:
        cpu_iqr_us = cpu_max_us - cpu_min_us
    return _profile_reply(
        "return",
        clock_name=clock_name,
        peak_mem_bytes=peak_mem_bytes,
        current_mem_bytes=current_mem_bytes,
        cpu_median_us=cpu_median_us,
        cpu_min_us=cpu_min_us,
        cpu_max_us=cpu_max_us,
        cpu_iqr_us=cpu_iqr_us,
        repeats_run=repeats_run,
        opcodes=opcodes,
    )


def _op_cov_start(req: dict[str, Any]) -> dict[str, Any]:
    global _cov, _cov_file
    module = req["module"]
    try:
        mod = sys.modules.get(module)
        if mod is None:
            mod = importlib.import_module(module)
    except KeyboardInterrupt:
        raise
    except BaseException as exc:
        return {"ok": False, "error": "import_failed", "detail": _exc_detail(exc)}
    path = getattr(mod, "__file__", None)
    if not path:
        return {"ok": False, "error": "not_found", "detail": f"module {module} has no __file__"}
    path = os.path.abspath(path)
    if _cov is not None:
        try:
            _cov.stop()
        except Exception:
            pass
        _cov = None
    try:
        import coverage
    except KeyboardInterrupt:
        raise
    except BaseException as exc:
        return {"ok": False, "error": "coverage_failed", "detail": _exc_detail(exc)}
    try:
        cov = coverage.Coverage(data_file=None, branch=True, include=[path])
        cov.erase()
        cov.start()
    except KeyboardInterrupt:
        raise
    except BaseException as exc:
        return {"ok": False, "error": "coverage_failed", "detail": _exc_detail(exc)}
    _cov = cov
    _cov_file = path
    return {"ok": True}


def _read_source_lines(path: str) -> list[str]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except OSError:
        return []


def _op_cov_stop(req: dict[str, Any]) -> dict[str, Any]:
    global _cov, _cov_file
    cov = _cov
    path = _cov_file
    if cov is None or path is None:
        return {"ok": False, "error": "not_started", "detail": "cov_start was not called"}
    span = req.get("span") or (1, 10**9)
    start_line, end_line = int(span[0]), int(span[1])
    try:
        cov.stop()
    finally:
        _cov = None
        _cov_file = None
    try:
        data = cov.get_data()
        analysis = cov._analyze(path)
        stats = analysis.branch_stats()
        missing = analysis.missing_branch_arcs()
    except KeyboardInterrupt:
        raise
    except BaseException as exc:
        return {"ok": False, "error": "coverage_failed", "detail": _exc_detail(exc)}
    try:
        executed = set(data.lines(path))
    except Exception:
        executed = set()
    source_lines = _read_source_lines(path)
    arcs_total = 0
    arcs_hit = 0
    unreached: list[tuple[int, str]] = []
    for line in sorted(stats):
        if line < start_line or line > end_line:
            continue
        total, taken = stats[line]
        arcs_total += int(total)
        arcs_hit += int(taken)
        if missing.get(line):
            cond = source_lines[line - 1].strip() if 0 < line <= len(source_lines) else ""
            unreached.append((line, cond))
    if arcs_total > 0:
        branch_pct = 100.0 * arcs_hit / arcs_total
    else:
        branch_pct = 100.0 if any(start_line <= line <= end_line for line in executed) else 0.0
    unreached.sort(key=lambda item: item[0])
    return {
        "ok": True,
        "branch_pct": branch_pct,
        "arcs_total": arcs_total,
        "arcs_hit": arcs_hit,
        "unreached": unreached,
    }


def _op_shutdown(req: dict[str, Any]) -> dict[str, Any]:
    global _cov, _cov_file
    if _cov is not None:
        try:
            _cov.stop()
        except Exception:
            pass
    _cov = None
    _cov_file = None
    return {"ok": True}


def main(argv: list[str] | None = None) -> int:
    global _normalize, _sandbox, _applied_sandbox
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    root = Path(args.root).resolve()
    proto_in, proto_out = _setup_streams()
    _fix_sys_path(root)
    here = Path(__file__).resolve().parent
    _normalize = _load_private("_seam_normalize", here / "normalize.py")
    proto = _load_private("_seam_protocol", here / "protocol.py")
    _sandbox = _load_private("_seam_sandbox", here / "sandbox.py")
    sys.addaudithook(_audit_hook)
    _start_watchdog(args.parent_pid)
    applied: list[str] = []
    if not args.no_sandbox and sys.platform.startswith("linux"):
        try:
            import coverage  # noqa: F401
        except BaseException:
            pass
        try:
            applied = list(_sandbox.apply_linux_sandbox(mem_limit_mb=args.mem_limit_mb))
        except (OSError, ValueError):
            applied = []
    _applied_sandbox = list(applied)
    handlers = {
        "hello": _op_hello,
        "load": _op_load,
        "call": _op_call,
        "profile": _op_profile,
        "cov_start": _op_cov_start,
        "cov_stop": _op_cov_stop,
        "shutdown": _op_shutdown,
    }
    while True:
        try:
            req = proto.read_frame(proto_in)
        except (EOFError, OSError):
            return 0
        except Exception:
            return 0
        op = req.get("op") if isinstance(req, dict) else None
        handler = handlers.get(op) if isinstance(op, str) else None
        if not isinstance(req, dict):
            reply: dict[str, Any] = {"ok": False, "error": "bad_request", "detail": "request is not a dict"}
        elif handler is None:
            reply = {"ok": False, "error": "bad_op", "detail": f"unknown op {op!r}"}
        else:
            try:
                reply = handler(req)
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                reply = {"ok": False, "error": "internal", "detail": _exc_detail(exc)}
        try:
            proto.write_frame(proto_out, reply)
        except (BrokenPipeError, OSError):
            return 0
        if op == "shutdown":
            return 0


if __name__ == "__main__":
    sys.exit(main())

"""Client for worker subprocesses. See docs/CONTRACTS.md section 4."""
from __future__ import annotations

import atexit
import os
import queue
import subprocess
import sys
import threading
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from seam_diff.model import Observation, ObservationKind, Span, UnreachedBranch
from seam_diff.protocol import read_frame, write_frame

_OP_TIMEOUT_S = 30.0
_CLOSE_GRACE_S = 2.0
_EOF = object()
_LIVE: "weakref.WeakSet[WorkerHandle]" = weakref.WeakSet()


@dataclass(frozen=True)
class LoadResult:
    ok: bool
    error: str | None = None
    detail: str | None = None


@dataclass(frozen=True)
class CovStats:
    branch_pct: float | None
    arcs_total: int
    arcs_hit: int
    unreached: tuple[UnreachedBranch, ...]


@dataclass(frozen=True)
class ProfileStats:
    kind: ObservationKind
    peak_mem_bytes: int = 0
    current_mem_bytes: int = 0
    cpu_median_us: float = 0.0
    cpu_min_us: float = 0.0
    cpu_max_us: float = 0.0
    cpu_iqr_us: float = 0.0
    repeats_run: int = 0
    opcodes: int = 0
    clock: str = ""
    io_event: str | None = None
    exc_type: str | None = None


class WorkerError(RuntimeError):
    pass


class WorkerLike(Protocol):
    def load(self, module: str, qualname: str) -> LoadResult: ...
    def call(
        self,
        module: str,
        qualname: str,
        args: tuple,
        kwargs: dict,
        seed: int,
        timeout_s: float,
    ) -> Observation: ...
    def cov_start(self, module: str) -> None: ...
    def cov_stop(self, module: str, span: Span) -> CovStats: ...


def _reader_loop(stream: Any, frames: "queue.Queue[Any]") -> None:
    try:
        while True:
            frames.put(read_frame(stream))
    except BaseException:
        frames.put(_EOF)


class WorkerHandle:
    def __init__(self, root: Path, *, side: str, hash_seed: str) -> None:
        self.root = Path(root)
        self.side = side
        self.hash_seed = str(hash_seed)
        self.pids: list[int] = []
        self._proc: subprocess.Popen[bytes] | None = None
        self._frames: "queue.Queue[Any]" = queue.Queue()
        self._reader: threading.Thread | None = None
        self._loaded: list[tuple[str, str]] = []
        self._cov_module: str | None = None
        self._closed = False

    def start(self) -> None:
        if self._closed:
            raise WorkerError("worker handle is closed")
        if self._proc is not None and self._proc.poll() is None:
            return
        self._spawn()
        try:
            reply = self._request({"op": "hello"}, timeout_s=_OP_TIMEOUT_S, allow_restart=False)
            if not reply.get("ok"):
                raise WorkerError(f"worker hello failed: {reply.get('detail')}")
        except BaseException:
            self._kill_current()
            raise

    def _spawn(self) -> None:
        worker = Path(__file__).resolve().parent / "worker.py"
        env = os.environ.copy()
        env.pop("FIREWORKS_API_KEY", None)  # target code never sees the model key
        env["PYTHONHASHSEED"] = self.hash_seed
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.Popen(
            [
                sys.executable,
                "-u",
                str(worker),
                "--root",
                str(self.root),
                "--parent-pid",
                str(os.getpid()),
            ],
            cwd=str(self.root),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        self._proc = proc
        try:
            self.pids.append(proc.pid)
            frames: "queue.Queue[Any]" = queue.Queue()
            self._frames = frames
            thread = threading.Thread(
                target=_reader_loop,
                args=(proc.stdout, frames),
                daemon=True,
                name=f"seam-reader-{self.side}-{proc.pid}",
            )
            thread.start()
            self._reader = thread
            _LIVE.add(self)
        except BaseException:
            self._kill_current()
            raise

    def _kill_current(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            try:
                proc.kill()
            except (ProcessLookupError, OSError):
                pass
            try:
                proc.wait(timeout=_CLOSE_GRACE_S)
            except BaseException:
                pass
        finally:
            self._close_streams(proc)

    @staticmethod
    def _close_streams(proc: subprocess.Popen[bytes]) -> None:
        for stream in (proc.stdin, proc.stdout):
            try:
                if stream is not None:
                    stream.close()
            except BaseException:
                pass

    def _request(
        self,
        req: dict[str, Any],
        *,
        timeout_s: float = _OP_TIMEOUT_S,
        allow_restart: bool = True,
    ) -> dict[str, Any]:
        proc = self._proc
        if proc is None:
            raise WorkerError("worker is not running")
        frames = self._frames
        try:
            write_frame(proc.stdin, req)
        except (BrokenPipeError, OSError, ValueError) as exc:
            if allow_restart:
                self._restart()
            raise WorkerError(f"worker write failed: {exc}") from exc
        try:
            reply = frames.get(timeout=timeout_s)
        except queue.Empty:
            if allow_restart:
                self._restart()
            raise WorkerError(f"worker timed out on {req.get('op')!r}")
        if reply is _EOF:
            if allow_restart:
                self._restart()
            raise WorkerError(f"worker exited during {req.get('op')!r}")
        if not isinstance(reply, dict):
            if allow_restart:
                self._restart()
            raise WorkerError(f"worker sent an invalid reply to {req.get('op')!r}")
        return reply

    def _restart(self) -> None:
        if self._closed:
            raise WorkerError("worker handle is closed")
        self._kill_current()
        try:
            self._spawn()
            for module, qualname in list(self._loaded):
                reply = self._request(
                    {"op": "load", "module": module, "qualname": qualname},
                    allow_restart=False,
                )
                if not reply.get("ok"):
                    raise WorkerError(
                        f"replay load failed for {module}:{qualname}: {reply.get('error')}"
                    )
            if self._cov_module is not None:
                reply = self._request(
                    {"op": "cov_start", "module": self._cov_module},
                    allow_restart=False,
                )
                if not reply.get("ok"):
                    raise WorkerError(
                        f"replay cov_start failed for {self._cov_module}: {reply.get('error')}"
                    )
        except BaseException:
            self._kill_current()
            raise

    def restart(self) -> None:
        self._restart()

    def load(self, module: str, qualname: str) -> LoadResult:
        reply = self._request({"op": "load", "module": module, "qualname": qualname})
        if reply.get("ok"):
            pair = (module, qualname)
            if pair not in self._loaded:
                self._loaded.append(pair)
            return LoadResult(True)
        return LoadResult(False, reply.get("error"), reply.get("detail"))

    def call(
        self,
        module: str,
        qualname: str,
        args: tuple,
        kwargs: dict,
        seed: int,
        timeout_s: float,
    ) -> Observation:
        proc = self._proc
        if self._closed or proc is None:
            raise WorkerError("worker is not running")
        frames = self._frames
        req = {
            "op": "call",
            "module": module,
            "qualname": qualname,
            "args": args,
            "kwargs": kwargs,
            "seed": seed,
        }
        try:
            write_frame(proc.stdin, req)
        except (BrokenPipeError, OSError, ValueError):
            self._restart()
            return Observation(kind="crash")
        try:
            reply = frames.get(timeout=timeout_s)
        except queue.Empty:
            kind = "crash" if proc.poll() is not None else "timeout"
            self._restart()
            return Observation(kind=kind)
        if reply is _EOF or not isinstance(reply, dict):
            self._restart()
            return Observation(kind="crash")
        if not reply.get("ok"):
            raise WorkerError(f"call failed: {reply.get('error')}: {reply.get('detail')}")
        return Observation(**reply["obs"])

    def profile(
        self,
        module: str,
        qualname: str,
        args: tuple,
        kwargs: dict,
        seed: int,
        timeout_s: float,
        *,
        repeats: int = 5,
        budget_s: float | None = None,
    ) -> ProfileStats:
        proc = self._proc
        if self._closed or proc is None:
            raise WorkerError("worker is not running")
        if budget_s is None:
            budget_s = max(0.05, min(1.5, timeout_s * 0.75))
        frames = self._frames
        req = {
            "op": "profile",
            "module": module,
            "qualname": qualname,
            "args": args,
            "kwargs": kwargs,
            "seed": seed,
            "repeats": repeats,
            "budget_s": budget_s,
        }
        try:
            write_frame(proc.stdin, req)
        except (BrokenPipeError, OSError, ValueError):
            self._restart()
            return ProfileStats(kind="crash")
        try:
            reply = frames.get(timeout=timeout_s)
        except queue.Empty:
            kind = "crash" if proc.poll() is not None else "timeout"
            self._restart()
            return ProfileStats(kind=kind)
        if reply is _EOF or not isinstance(reply, dict):
            self._restart()
            return ProfileStats(kind="crash")
        if not reply.get("ok"):
            raise WorkerError(f"profile failed: {reply.get('error')}: {reply.get('detail')}")
        return ProfileStats(**reply["profile"])

    def cov_start(self, module: str) -> None:
        reply = self._request({"op": "cov_start", "module": module})
        if not reply.get("ok"):
            raise WorkerError(f"cov_start failed: {reply.get('error')}: {reply.get('detail')}")
        self._cov_module = module

    def cov_stop(self, module: str, span: Span) -> CovStats:
        reply = self._request(
            {"op": "cov_stop", "module": module, "span": (span.start, span.end)}
        )
        self._cov_module = None
        if not reply.get("ok"):
            raise WorkerError(f"cov_stop failed: {reply.get('error')}: {reply.get('detail')}")
        unreached = tuple(
            UnreachedBranch(int(line), str(cond)) for line, cond in reply.get("unreached", ())
        )
        return CovStats(
            branch_pct=reply.get("branch_pct"),
            arcs_total=int(reply.get("arcs_total", 0)),
            arcs_hit=int(reply.get("arcs_hit", 0)),
            unreached=unreached,
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        proc = self._proc
        self._proc = None
        try:
            if proc is None:
                return
            try:
                if proc.poll() is None:
                    try:
                        write_frame(proc.stdin, {"op": "shutdown"})
                    except BaseException:
                        pass
                    try:
                        proc.wait(timeout=_CLOSE_GRACE_S)
                    except BaseException:
                        pass
                try:
                    proc.kill()
                except (ProcessLookupError, OSError):
                    pass
                try:
                    proc.wait(timeout=_CLOSE_GRACE_S)
                except BaseException:
                    pass
            finally:
                self._close_streams(proc)
        finally:
            _LIVE.discard(self)


class WorkerPool:
    def __init__(self, base_root: Path, head_root: Path) -> None:
        self.old = WorkerHandle(Path(base_root), side="old", hash_seed="1")
        self.new = WorkerHandle(Path(head_root), side="new", hash_seed="2")
        self.old2 = WorkerHandle(Path(base_root), side="old2", hash_seed="3")

    def __enter__(self) -> "WorkerPool":
        try:
            for handle in (self.old, self.new, self.old2):
                handle.start()
        except BaseException:
            for handle in (self.old, self.new, self.old2):
                try:
                    handle.close()
                except BaseException:
                    pass
            raise
        return self

    def __exit__(self, *exc: Any) -> None:
        first: BaseException | None = None
        for handle in (self.old, self.new, self.old2):
            try:
                handle.close()
            except BaseException as err:
                if first is None:
                    first = err
        if first is not None:
            raise first

    def all_pids(self) -> list[int]:
        pids: list[int] = []
        for handle in (self.old, self.new, self.old2):
            pids.extend(handle.pids)
        return pids


def _close_live_handles() -> None:
    for handle in list(_LIVE):
        try:
            handle.close()
        except BaseException:
            pass


atexit.register(_close_live_handles)

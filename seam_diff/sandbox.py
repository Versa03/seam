"""OS-level worker process sandboxing. See docs/CONTRACTS.md section 16.2.

Standard library, ctypes, and resource only. This module imports nothing from seam_diff so
worker.py can load it by file path under a private module name.
"""
from __future__ import annotations

import ctypes
import os
import platform
import sys
from collections.abc import Iterable, Mapping
from typing import Any

_SECRET_EXACT = frozenset(
    {
        "FIREWORKS_API_KEY",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
    }
)
_SECRET_MARKERS = (
    "SECRET",
    "TOKEN",
    "PASSWORD",
    "API_KEY",
    "CREDENTIAL",
    "PRIVATE_KEY",
)


def sanitized_worker_env(
    base_env: Mapping[str, str],
    *,
    hash_seed: str,
    temp_dir: "os.PathLike[str] | str | None" = None,
) -> dict[str, str]:
    """Copy an environment with secrets stripped and worker-only values applied."""
    env: dict[str, str] = {}
    for key, value in base_env.items():
        if key == "SEAM_E2E_TAG":
            env[key] = value
            continue
        upper = str(key).upper()
        if upper in _SECRET_EXACT or any(marker in upper for marker in _SECRET_MARKERS):
            continue
        env[key] = value
    env["PYTHONHASHSEED"] = str(hash_seed)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if temp_dir is not None:
        temp_text = os.fspath(temp_dir)
        env["TEMP"] = temp_text
        env["TMP"] = temp_text
        env["TMPDIR"] = temp_text
    return env


# --- Windows Job Object sandbox -------------------------------------------------------------

JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x0008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x0100
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectExtendedLimitInformation = 9
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_KERNEL32: Any = None


def _kernel32() -> Any:
    global _KERNEL32
    if _KERNEL32 is not None:
        return _KERNEL32
    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    dll.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    dll.CreateJobObjectW.restype = ctypes.c_void_p
    dll.SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    dll.SetInformationJobObject.restype = ctypes.c_int
    dll.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    dll.AssignProcessToJobObject.restype = ctypes.c_int
    dll.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    dll.OpenProcess.restype = ctypes.c_void_p
    dll.CloseHandle.argtypes = [ctypes.c_void_p]
    dll.CloseHandle.restype = ctypes.c_int
    dll.GetCurrentProcess.argtypes = []
    dll.GetCurrentProcess.restype = ctypes.c_void_p
    dll.IsProcessInJob.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int),
    ]
    dll.IsProcessInJob.restype = ctypes.c_int
    _KERNEL32 = dll
    return dll


class WindowsJobSandbox:
    def __init__(self, *, mem_limit_mb: int = 1024, active_process_limit: int = 1) -> None:
        if os.name != "nt":
            raise OSError("WindowsJobSandbox is only available on Windows")
        if int(mem_limit_mb) <= 0:
            raise ValueError("mem_limit_mb must be positive")
        if int(active_process_limit) < 1:
            raise ValueError("active_process_limit must be at least 1")
        self.mem_limit_mb = int(mem_limit_mb)
        self.active_process_limit = int(active_process_limit)
        self._kernel32 = _kernel32()
        handle = self._kernel32.CreateJobObjectW(None, None)
        if not handle:
            err = ctypes.get_last_error()
            raise OSError(err, f"CreateJobObjectW failed: {ctypes.FormatError(err)}")
        self._handle: int | None = handle
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | JOB_OBJECT_LIMIT_PROCESS_MEMORY
        )
        info.BasicLimitInformation.ActiveProcessLimit = self.active_process_limit
        info.ProcessMemoryLimit = self.mem_limit_mb * 1024 * 1024
        ok = self._kernel32.SetInformationJobObject(
            handle,
            JobObjectExtendedLimitInformation,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            err = ctypes.get_last_error()
            self.close()
            raise OSError(err, f"SetInformationJobObject failed: {ctypes.FormatError(err)}")

    def assign_process(self, proc_handle: int) -> bool:
        if self._handle is None:
            return False
        handle = proc_handle
        if hasattr(handle, "_handle"):
            handle = handle._handle
        if handle is None:
            return False
        try:
            value = int(handle)
        except (TypeError, ValueError):
            return False
        if value == 0:
            return False
        result = self._kernel32.AssignProcessToJobObject(self._handle, value)
        return bool(result)

    def assign_pid(self, pid: int) -> bool:
        if self._handle is None:
            return False
        try:
            pid_value = int(pid)
        except (TypeError, ValueError):
            return False
        if pid_value <= 0:
            return False
        handle = self._kernel32.OpenProcess(
            PROCESS_SET_QUOTA | PROCESS_TERMINATE, 0, pid_value
        )
        if not handle:
            return False
        try:
            result = self._kernel32.AssignProcessToJobObject(self._handle, handle)
            return bool(result)
        finally:
            self._kernel32.CloseHandle(handle)

    def close(self) -> None:
        handle = self._handle
        if handle is None:
            return
        self._handle = None
        self._kernel32.CloseHandle(handle)

    def __enter__(self) -> "WindowsJobSandbox":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def is_in_windows_job() -> bool:
    if os.name != "nt":
        return False
    kernel32 = _kernel32()
    in_job = ctypes.c_int(0)
    ok = kernel32.IsProcessInJob(
        kernel32.GetCurrentProcess(), None, ctypes.byref(in_job)
    )
    if not ok:
        return False
    return bool(in_job.value)


# --- Linux seccomp-bpf sandbox --------------------------------------------------------------

SECCOMP_RET_ALLOW = 0x7FFF0000
SECCOMP_RET_ERRNO = 0x00050000
SECCOMP_RET_EPERM = SECCOMP_RET_ERRNO | 1
SECCOMP_RET_ENOSYS = SECCOMP_RET_ERRNO | 38

AUDIT_ARCH_X86_64 = 0xC000003E
AUDIT_ARCH_AARCH64 = 0xC00000B7

CLONE_THREAD = 0x00010000
OPEN_WRITE_FLAGS = 0x643

_BPF_LD_W_ABS = 0x20
_BPF_ALU_AND_K = 0x54
_BPF_JMP_JEQ_K = 0x15
_BPF_RET_K = 0x06

_X86_64_SYSCALLS = {
    "execve": 59,
    "execveat": 322,
    "fork": 57,
    "vfork": 58,
    "clone": 56,
    "clone3": 435,
    "socket": 41,
    "connect": 42,
    "accept": 43,
    "sendto": 44,
    "bind": 49,
    "listen": 50,
    "accept4": 288,
    "openat": 257,
    "open": 2,
    "openat2": 437,
    "creat": 85,
    "unlink": 87,
    "unlinkat": 263,
    "rename": 82,
    "renameat": 264,
    "renameat2": 316,
    "mkdir": 83,
    "mkdirat": 258,
    "rmdir": 84,
    "symlink": 88,
    "symlinkat": 266,
    "link": 86,
    "linkat": 265,
    "chmod": 90,
    "fchmod": 91,
    "fchmodat": 268,
    "truncate": 76,
    "ftruncate": 77,
}

_AARCH64_SYSCALLS = {
    "execve": 221,
    "execveat": 281,
    "clone": 220,
    "clone3": 435,
    "socket": 198,
    "connect": 203,
    "accept": 202,
    "sendto": 206,
    "bind": 200,
    "listen": 201,
    "accept4": 242,
    "openat": 56,
    "openat2": 437,
    "unlinkat": 35,
    "renameat": 38,
    "renameat2": 276,
    "mkdirat": 34,
    "symlinkat": 36,
    "linkat": 37,
    "fchmod": 52,
    "fchmodat": 53,
    "truncate": 45,
    "ftruncate": 46,
}

_ALWAYS_EPERM = (
    "execve",
    "execveat",
    "fork",
    "vfork",
    "socket",
    "connect",
    "accept",
    "sendto",
    "bind",
    "listen",
    "accept4",
    "creat",
    "unlink",
    "unlinkat",
    "rename",
    "renameat",
    "renameat2",
    "mkdir",
    "mkdirat",
    "rmdir",
    "symlink",
    "symlinkat",
    "link",
    "linkat",
    "chmod",
    "fchmod",
    "fchmodat",
    "truncate",
    "ftruncate",
)

_ENOSYS_SYSCALLS = ("clone3", "openat2")


def _normalize_arch(arch: str) -> str:
    key = str(arch).strip().lower()
    if key in ("x86_64", "amd64"):
        return "x86_64"
    if key in ("aarch64", "arm64"):
        return "aarch64"
    raise ValueError(f"unsupported architecture: {arch!r}")


class _BpfBuilder:
    def __init__(self) -> None:
        self._items: list[tuple[int, int | str, int | str, int]] = []
        self._labels: dict[str, int] = {}

    def label(self, name: str) -> None:
        if name in self._labels:
            raise ValueError(f"duplicate label: {name}")
        self._labels[name] = len(self._items)

    def ld_w_abs(self, offset: int) -> None:
        self._items.append((_BPF_LD_W_ABS, 0, 0, offset))

    def and_k(self, value: int) -> None:
        self._items.append((_BPF_ALU_AND_K, 0, 0, value))

    def jeq_k(self, value: int, *, jt: int | str = 0, jf: int | str = 0) -> None:
        self._items.append((_BPF_JMP_JEQ_K, jt, jf, value))

    def ret_k(self, value: int) -> None:
        self._items.append((_BPF_RET_K, 0, 0, value))

    def build(self) -> list[tuple[int, int, int, int]]:
        out: list[tuple[int, int, int, int]] = []
        for index, (code, jt, jf, k) in enumerate(self._items):
            if code == _BPF_JMP_JEQ_K:
                jt_value = self._resolve(jt, index)
                jf_value = self._resolve(jf, index)
            else:
                jt_value = 0
                jf_value = 0
            out.append((code, jt_value, jf_value, k))
        return out

    def _resolve(self, target: int | str, index: int) -> int:
        if isinstance(target, str):
            if target not in self._labels:
                raise ValueError(f"unknown label: {target}")
            offset = self._labels[target] - (index + 1)
        else:
            offset = int(target)
        if offset < 0 or offset > 255:
            raise ValueError(f"jump offset out of range: {offset}")
        return offset


def build_seccomp_bpf(arch: str) -> list[tuple[int, int, int, int]]:
    normalized = _normalize_arch(arch)
    if normalized == "x86_64":
        audit_arch = AUDIT_ARCH_X86_64
        syscalls = _X86_64_SYSCALLS
    else:
        audit_arch = AUDIT_ARCH_AARCH64
        syscalls = _AARCH64_SYSCALLS

    b = _BpfBuilder()
    b.ld_w_abs(4)
    b.jeq_k(audit_arch, jt="arch_ok", jf=0)
    b.ret_k(SECCOMP_RET_EPERM)
    b.label("arch_ok")
    b.ld_w_abs(0)

    for name in _ALWAYS_EPERM:
        if name in syscalls:
            b.jeq_k(syscalls[name], jt="deny", jf=0)
    for name in _ENOSYS_SYSCALLS:
        if name in syscalls:
            b.jeq_k(syscalls[name], jt="enosys", jf=0)

    b.jeq_k(syscalls["clone"], jt=0, jf="skip_clone")
    b.ld_w_abs(16)
    b.and_k(CLONE_THREAD)
    b.jeq_k(0, jt=0, jf=1)
    b.ret_k(SECCOMP_RET_EPERM)
    b.ret_k(SECCOMP_RET_ALLOW)
    b.label("skip_clone")

    b.jeq_k(syscalls["openat"], jt=0, jf="skip_openat")
    b.ld_w_abs(32)
    b.and_k(OPEN_WRITE_FLAGS)
    b.jeq_k(0, jt=0, jf=1)
    b.ret_k(SECCOMP_RET_ALLOW)
    b.ret_k(SECCOMP_RET_EPERM)
    b.label("skip_openat")

    if "open" in syscalls:
        b.jeq_k(syscalls["open"], jt=0, jf="skip_open")
        b.ld_w_abs(24)
        b.and_k(OPEN_WRITE_FLAGS)
        b.jeq_k(0, jt=0, jf=1)
        b.ret_k(SECCOMP_RET_ALLOW)
        b.ret_k(SECCOMP_RET_EPERM)
        b.label("skip_open")

    b.label("allow")
    b.ret_k(SECCOMP_RET_ALLOW)
    b.label("deny")
    b.ret_k(SECCOMP_RET_EPERM)
    b.label("enosys")
    b.ret_k(SECCOMP_RET_ENOSYS)
    return b.build()


class _SockFilter(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_uint16),
        ("jt", ctypes.c_uint8),
        ("jf", ctypes.c_uint8),
        ("k", ctypes.c_uint32),
    ]


class _SockFprog(ctypes.Structure):
    _fields_ = [
        ("len", ctypes.c_uint16),
        ("filter", ctypes.POINTER(_SockFilter)),
    ]


def apply_linux_sandbox(*, mem_limit_mb: int = 1024, max_nofile: int = 256) -> list[str]:
    if isinstance(mem_limit_mb, bool) or not isinstance(mem_limit_mb, int) or mem_limit_mb <= 0:
        raise ValueError("mem_limit_mb must be a positive integer")
    if not sys.platform.startswith("linux"):
        raise OSError("Linux sandbox is only available on Linux")
    import resource
    import signal

    rlimit_applied = False

    def try_setrlimit(which: int, soft: int, hard: int) -> None:
        nonlocal rlimit_applied
        try:
            resource.setrlimit(which, (soft, hard))
            rlimit_applied = True
        except (OSError, ValueError):
            pass

    try_setrlimit(resource.RLIMIT_CORE, 0, 0)
    try:
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    except (OSError, ValueError):
        pass
    try_setrlimit(resource.RLIMIT_FSIZE, 0, 0)

    mem_bytes = int(mem_limit_mb) * 1024 * 1024
    if mem_bytes > 0:
        _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        target = mem_bytes
        if hard != resource.RLIM_INFINITY:
            target = min(target, hard)
        try_setrlimit(resource.RLIMIT_AS, target, target)

    cap = int(max_nofile)
    if cap > 0:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        target = cap
        if hard != resource.RLIM_INFINITY:
            target = min(target, hard)
        soft_target = target
        if soft != resource.RLIM_INFINITY:
            soft_target = min(soft, target)
        try_setrlimit(resource.RLIMIT_NOFILE, soft_target, target)

    layers: list[str] = []
    if rlimit_applied:
        layers.append("rlimit")

    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
    except OSError:
        libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [
        ctypes.c_int,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
    ]
    libc.prctl.restype = ctypes.c_int

    pr_set_no_new_privs = 38
    pr_set_seccomp = 22
    seccomp_mode_filter = 2

    ctypes.set_errno(0)
    if libc.prctl(pr_set_no_new_privs, 1, 0, 0, 0) != 0:
        err = ctypes.get_errno()
        raise OSError(err, f"prctl(PR_SET_NO_NEW_PRIVS) failed: {os.strerror(err)}")
    layers.append("no_new_privs")

    try:
        arch_name = _normalize_arch(platform.machine())
    except ValueError:
        arch_name = None
    if arch_name is not None:
        program = build_seccomp_bpf(arch_name)
        filters = (_SockFilter * len(program))(
            *[_SockFilter(code, jt, jf, k) for code, jt, jf, k in program]
        )
        fprog = _SockFprog()
        fprog.len = len(program)
        fprog.filter = ctypes.cast(filters, ctypes.POINTER(_SockFilter))
        ctypes.set_errno(0)
        rc = libc.prctl(
            pr_set_seccomp, seccomp_mode_filter, ctypes.addressof(fprog), 0, 0
        )
        if rc != 0:
            err = ctypes.get_errno()
            raise OSError(err, f"prctl(PR_SET_SECCOMP) failed: {os.strerror(err)}")
        layers.append("seccomp")
    return layers


def _linux_proc_status() -> dict[str, str]:
    fields: dict[str, str] = {}
    try:
        with open("/proc/self/status", "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if ":" in line:
                    key, value = line.split(":", 1)
                    fields[key.strip()] = value.strip()
    except OSError:
        pass
    return fields


def detect_active_layers(
    *, include_audit: bool = True, applied: Iterable[str] = ()
) -> list[str]:
    found: set[str] = set()
    applied_list: list[str] = []
    if applied is not None:
        for name in applied:
            text = str(name)
            applied_list.append(text)
            found.add(text)

    if os.name == "nt":
        if is_in_windows_job():
            found.add("job_object")
    elif sys.platform.startswith("linux"):
        status = _linux_proc_status()
        if status.get("Seccomp", "") == "2":
            found.add("seccomp")
        if status.get("NoNewPrivs", "") == "1":
            found.add("no_new_privs")
        try:
            import resource

            if resource.getrlimit(resource.RLIMIT_FSIZE) == (0, 0):
                found.add("rlimit")
        except (ImportError, OSError, ValueError):
            pass

    found.discard("audit_hook")
    order = ("rlimit", "no_new_privs", "seccomp", "job_object")
    result = [name for name in order if name in found]
    for name in applied_list:
        if name != "audit_hook" and name not in result:
            result.append(name)
    if include_audit:
        result.append("audit_hook")
    return result

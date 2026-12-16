"""Tests for seam_diff.sandbox: env sanitization, seccomp BPF, and OS-level job limits."""
from __future__ import annotations

import ctypes
import errno
import json
import os
import struct
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import psutil
import pytest

from seam_diff import sandbox
from seam_diff.model import Span
from seam_diff.normalize import normalize
from seam_diff.pool import WorkerHandle, WorkerPool

REPO_ROOT = Path(__file__).resolve().parent.parent

AUDIT_ARCH_X86_64 = 0xC000003E
AUDIT_ARCH_AARCH64 = 0xC00000B7
RET_ALLOW = 0x7FFF0000
RET_EPERM = 0x00050001
RET_ENOSYS = 0x00050026

X86_64_BLOCKED = {
    "execve": 59,
    "execveat": 322,
    "fork": 57,
    "vfork": 58,
    "socket": 41,
    "connect": 42,
    "accept": 43,
    "sendto": 44,
    "bind": 49,
    "listen": 50,
    "accept4": 288,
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

AARCH64_BLOCKED = {
    "execve": 221,
    "execveat": 281,
    "socket": 198,
    "connect": 203,
    "accept": 202,
    "sendto": 206,
    "bind": 200,
    "listen": 201,
    "accept4": 242,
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


def run_bpf(program, *, nr: int, arch: int, args=()) -> int:
    padded = list(args) + [0] * (6 - len(args))
    blob = struct.pack("<IIQ6Q", nr & 0xFFFFFFFF, arch & 0xFFFFFFFF, 0, *padded)
    pc = 0
    accumulator = 0
    for _ in range(10000):
        assert 0 <= pc < len(program), "program jumped out of range"
        code, jt, jf, k = program[pc]
        if code == 0x20:
            accumulator = int.from_bytes(blob[k : k + 4], "little")
            pc += 1
        elif code == 0x54:
            accumulator &= k
            pc += 1
        elif code == 0x15:
            pc += 1 + (jt if accumulator == k else jf)
        elif code == 0x06:
            return k
        else:
            raise AssertionError(f"unexpected opcode {code:#x}")
    raise AssertionError("program did not return")


def assert_program_shape(program) -> None:
    assert program
    for code, jt, jf, k in program:
        assert isinstance(code, int) and 0 <= code <= 0xFFFF
        assert isinstance(jt, int) and 0 <= jt <= 0xFF
        assert isinstance(jf, int) and 0 <= jf <= 0xFF
        assert isinstance(k, int) and 0 <= k <= 0xFFFFFFFF
    for index, (code, jt, jf, _k) in enumerate(program):
        if code == 0x15:
            for offset in (jt, jf):
                assert 0 <= index + 1 + offset < len(program)


# --- environment sanitization ---------------------------------------------------------------


def test_sanitized_worker_env_strips_secrets_and_preserves_runtime_keys():
    base = {
        "FIREWORKS_API_KEY": "fw-secret",
        "GITHUB_TOKEN": "gh-token",
        "GH_TOKEN": "gh-token-2",
        "OPENAI_API_KEY": "oai",
        "ANTHROPIC_API_KEY": "ant",
        "AWS_SECRET_ACCESS_KEY": "aws-secret",
        "AWS_SESSION_TOKEN": "aws-session",
        "MY_SERVICE_SECRET": "s",
        "CUSTOM_TOKEN": "t",
        "DB_PASSWORD": "p",
        "OTHER_API_KEY": "k",
        "GOOGLE_CREDENTIAL": "c",
        "SSH_PRIVATE_KEY": "pk",
        "lowercase_token": "low",
        "Mixed_Case_Password": "mix",
        "SEAM_E2E_TAG": "tag-123",
        "PATH": "/usr/bin",
        "SYSTEMROOT": "C:\\Windows",
        "PYTHONPATH": "src",
        "HOME": "/home/user",
        "KEYBOARD_LAYOUT": "us",
        "MONKEY": "banana",
        "TEMP": "C:\\old-temp",
    }
    temp = Path("worker-temp-dir")
    env = sandbox.sanitized_worker_env(base, hash_seed="42", temp_dir=temp)
    removed = [
        "FIREWORKS_API_KEY",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "MY_SERVICE_SECRET",
        "CUSTOM_TOKEN",
        "DB_PASSWORD",
        "OTHER_API_KEY",
        "GOOGLE_CREDENTIAL",
        "SSH_PRIVATE_KEY",
        "lowercase_token",
        "Mixed_Case_Password",
    ]
    for key in removed:
        assert key not in env
    assert env["SEAM_E2E_TAG"] == "tag-123"
    assert env["PATH"] == "/usr/bin"
    assert env["SYSTEMROOT"] == "C:\\Windows"
    assert env["PYTHONPATH"] == "src"
    assert env["HOME"] == "/home/user"
    assert env["KEYBOARD_LAYOUT"] == "us"
    assert env["MONKEY"] == "banana"
    assert env["PYTHONHASHSEED"] == "42"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert env["TEMP"] == str(temp)
    assert env["TMP"] == str(temp)
    assert env["TMPDIR"] == str(temp)
    assert base["TEMP"] == "C:\\old-temp"
    assert env is not base


def test_sanitized_worker_env_accepts_string_temp_dir_and_overrides_hash_seed():
    base = {
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "0",
        "TEMP": "old",
        "TMP": "old2",
        "TMPDIR": "old3",
    }
    env = sandbox.sanitized_worker_env(base, hash_seed="3", temp_dir="C:\\isolated")
    assert env["PYTHONHASHSEED"] == "3"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert env["TEMP"] == "C:\\isolated"
    assert env["TMP"] == "C:\\isolated"
    assert env["TMPDIR"] == "C:\\isolated"


def test_sanitized_worker_env_without_temp_dir_keeps_base_temp_keys():
    base = {"TEMP": "keep1", "TMP": "keep2", "TMPDIR": "keep3", "PATH": "p"}
    env = sandbox.sanitized_worker_env(base, hash_seed="1")
    assert env["TEMP"] == "keep1"
    assert env["TMP"] == "keep2"
    assert env["TMPDIR"] == "keep3"
    assert env["PATH"] == "p"


def test_detect_active_layers_combines_applied_and_audit_flag():
    layers = sandbox.detect_active_layers(applied=["custom", "custom", "audit_hook"])
    assert layers.count("custom") == 1
    assert layers.count("audit_hook") == 1
    assert layers[-1] == "audit_hook"
    without_audit = sandbox.detect_active_layers(
        include_audit=False, applied=["custom", "audit_hook"]
    )
    assert "audit_hook" not in without_audit
    assert "custom" in without_audit


# --- seccomp BPF builder --------------------------------------------------------------------


@pytest.mark.parametrize("arch", ["x86_64", "amd64", "aarch64", "arm64"])
def test_build_seccomp_bpf_shape(arch):
    program = sandbox.build_seccomp_bpf(arch)
    assert_program_shape(program)
    assert len(program) < 4096
    assert all(code in (0x20, 0x54, 0x15, 0x06) for code, _jt, _jf, _k in program)


@pytest.mark.parametrize(
    "first,second",
    [("x86_64", "amd64"), ("aarch64", "arm64")],
)
def test_build_seccomp_bpf_arch_aliases_match(first, second):
    assert sandbox.build_seccomp_bpf(first) == sandbox.build_seccomp_bpf(second)


@pytest.mark.parametrize("arch", ["i386", "riscv64", "x86", "", "armv7"])
def test_build_seccomp_bpf_rejects_unknown_arch(arch):
    with pytest.raises(ValueError):
        sandbox.build_seccomp_bpf(arch)


@pytest.mark.parametrize(
    "arch,audit_arch,blocked",
    [
        ("x86_64", AUDIT_ARCH_X86_64, X86_64_BLOCKED),
        ("aarch64", AUDIT_ARCH_AARCH64, AARCH64_BLOCKED),
    ],
)
def test_always_blocked_syscalls_return_eperm(arch, audit_arch, blocked):
    program = sandbox.build_seccomp_bpf(arch)
    for name, number in blocked.items():
        result = run_bpf(program, nr=number, arch=audit_arch)
        assert result == RET_EPERM, (arch, name, number, hex(result))


@pytest.mark.parametrize(
    "arch,audit_arch,allowed",
    [
        ("x86_64", AUDIT_ARCH_X86_64, [0, 1, 3, 39, 60, 262, 9999]),
        ("aarch64", AUDIT_ARCH_AARCH64, [0, 1, 57, 63, 93, 172, 9999]),
    ],
)
def test_ordinary_syscalls_fall_through_to_allow(arch, audit_arch, allowed):
    program = sandbox.build_seccomp_bpf(arch)
    for number in allowed:
        assert run_bpf(program, nr=number, arch=audit_arch) == RET_ALLOW


@pytest.mark.parametrize(
    "arch,audit_arch,wrong_arches",
    [
        ("x86_64", AUDIT_ARCH_X86_64, [AUDIT_ARCH_AARCH64, 0x40000003, 0]),
        ("aarch64", AUDIT_ARCH_AARCH64, [AUDIT_ARCH_X86_64, 0x40000003, 0]),
    ],
)
def test_wrong_arch_returns_eperm(arch, audit_arch, wrong_arches):
    program = sandbox.build_seccomp_bpf(arch)
    for wrong in wrong_arches:
        assert run_bpf(program, nr=0, arch=wrong) == RET_EPERM
        assert run_bpf(program, nr=9999, arch=wrong) == RET_EPERM


@pytest.mark.parametrize(
    "arch,audit_arch",
    [("x86_64", AUDIT_ARCH_X86_64), ("aarch64", AUDIT_ARCH_AARCH64)],
)
def test_clone3_and_openat2_return_enosys(arch, audit_arch):
    program = sandbox.build_seccomp_bpf(arch)
    for number in (435, 437):
        assert run_bpf(program, nr=number, arch=audit_arch) == RET_ENOSYS
        assert run_bpf(program, nr=number, arch=audit_arch, args=(0, 0, 0x1)) == RET_ENOSYS


@pytest.mark.parametrize(
    "arch,audit_arch,clone_nr",
    [("x86_64", AUDIT_ARCH_X86_64, 56), ("aarch64", AUDIT_ARCH_AARCH64, 220)],
)
def test_clone_thread_allowed_and_process_clone_blocked(arch, audit_arch, clone_nr):
    program = sandbox.build_seccomp_bpf(arch)
    assert run_bpf(program, nr=clone_nr, arch=audit_arch, args=(0x00010000,)) == RET_ALLOW
    assert (
        run_bpf(program, nr=clone_nr, arch=audit_arch, args=(0x00010000 | 0x00000100,))
        == RET_ALLOW
    )
    assert run_bpf(program, nr=clone_nr, arch=audit_arch, args=(0,)) == RET_EPERM
    assert run_bpf(program, nr=clone_nr, arch=audit_arch, args=(0x00000100,)) == RET_EPERM
    high_only = 0x00010000_00000000
    assert run_bpf(program, nr=clone_nr, arch=audit_arch, args=(high_only,)) == RET_EPERM
    assert (
        run_bpf(program, nr=clone_nr, arch=audit_arch, args=(high_only | 0x00010000,))
        == RET_ALLOW
    )


@pytest.mark.parametrize(
    "arch,audit_arch,openat_nr",
    [("x86_64", AUDIT_ARCH_X86_64, 257), ("aarch64", AUDIT_ARCH_AARCH64, 56)],
)
def test_openat_read_only_allowed_and_write_flags_blocked(arch, audit_arch, openat_nr):
    program = sandbox.build_seccomp_bpf(arch)

    def check(flags: int) -> int:
        return run_bpf(program, nr=openat_nr, arch=audit_arch, args=(0, 0, flags))

    for flags in (0, 0x80000, 0x80000 | 0x10000, 0x40000000):
        assert check(flags) == RET_ALLOW
    for flags in (0x1, 0x2, 0x40, 0x200, 0x400, 0x241, 0x402, 0x643):
        assert check(flags) == RET_EPERM
    assert check(0x1_00000000) == RET_ALLOW


def test_open_x86_checks_args_one_flags():
    program = sandbox.build_seccomp_bpf("x86_64")

    def check(flags: int) -> int:
        return run_bpf(program, nr=2, arch=AUDIT_ARCH_X86_64, args=(0, flags))

    assert check(0) == RET_ALLOW
    assert check(0x80000) == RET_ALLOW
    for flags in (0x1, 0x2, 0x40, 0x200, 0x400, 0x241):
        assert check(flags) == RET_EPERM
    assert check(0x1_00000000) == RET_ALLOW


def test_aarch64_table_does_not_block_x86_only_numbers():
    program = sandbox.build_seccomp_bpf("aarch64")
    for number in (2, 57, 58, 82, 83, 84, 85, 86, 87, 88, 90):
        assert run_bpf(program, nr=number, arch=AUDIT_ARCH_AARCH64) == RET_ALLOW


# --- Windows Job Object sandbox -------------------------------------------------------------


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_windows_job_struct_layout_matches_abi():
    pointer_size = ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(sandbox.IO_COUNTERS) == 48
    if pointer_size == 8:
        assert ctypes.sizeof(sandbox.JOBOBJECT_BASIC_LIMIT_INFORMATION) == 64
        assert ctypes.sizeof(sandbox.JOBOBJECT_EXTENDED_LIMIT_INFORMATION) == 144
    else:
        assert ctypes.sizeof(sandbox.JOBOBJECT_BASIC_LIMIT_INFORMATION) == 48
        assert ctypes.sizeof(sandbox.JOBOBJECT_EXTENDED_LIMIT_INFORMATION) == 112
    info = sandbox.JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    assert hasattr(info, "PeakProcessMemoryUsed")
    assert hasattr(info, "PeakJobMemoryUsed")


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_windows_job_validates_limits():
    with pytest.raises(ValueError):
        sandbox.WindowsJobSandbox(mem_limit_mb=0)
    with pytest.raises(ValueError):
        sandbox.WindowsJobSandbox(active_process_limit=0)


_BREAKOUT_CHILD = r'''
import ctypes
import json
import subprocess
import sys
import time

sys.path.insert(0, sys.argv[1])
from seam_diff.sandbox import is_in_windows_job

sys.stdin.readline()
result = {"in_job": is_in_windows_job()}

try:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    result["subprocess"] = "started"
    try:
        proc.kill()
        proc.wait(timeout=5)
    except Exception:
        pass
except BaseException as exc:
    result["subprocess"] = type(exc).__name__

class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("lpReserved", ctypes.c_wchar_p),
        ("lpDesktop", ctypes.c_wchar_p),
        ("lpTitle", ctypes.c_wchar_p),
        ("dwX", ctypes.c_uint32),
        ("dwY", ctypes.c_uint32),
        ("dwXSize", ctypes.c_uint32),
        ("dwYSize", ctypes.c_uint32),
        ("dwXCountChars", ctypes.c_uint32),
        ("dwYCountChars", ctypes.c_uint32),
        ("dwFillAttribute", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("wShowWindow", ctypes.c_uint16),
        ("cbReserved2", ctypes.c_uint16),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", ctypes.c_void_p),
        ("hStdOutput", ctypes.c_void_p),
        ("hStdError", ctypes.c_void_p),
    ]

class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", ctypes.c_void_p),
        ("hThread", ctypes.c_void_p),
        ("dwProcessId", ctypes.c_uint32),
        ("dwThreadId", ctypes.c_uint32),
    ]

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateProcessW.argtypes = [
    ctypes.c_wchar_p,
    ctypes.c_wchar_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.c_uint32,
    ctypes.c_void_p,
    ctypes.c_wchar_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
]
kernel32.CreateProcessW.restype = ctypes.c_int
kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
kernel32.CloseHandle.restype = ctypes.c_int

startup = STARTUPINFOW()
startup.cb = ctypes.sizeof(startup)
info = PROCESS_INFORMATION()
command = ctypes.create_unicode_buffer("cmd.exe /c exit 0")
ctypes.set_last_error(0)
ok = kernel32.CreateProcessW(
    None,
    command,
    None,
    None,
    0,
    0,
    None,
    None,
    ctypes.byref(startup),
    ctypes.byref(info),
)
result["createprocess_ok"] = bool(ok)
result["createprocess_error"] = ctypes.get_last_error()
if ok:
    kernel32.CloseHandle(info.hThread)
    kernel32.CloseHandle(info.hProcess)
print(json.dumps(result), flush=True)
time.sleep(60)
'''

_MEMORY_CHILD = r'''
import json
import sys
import time

sys.stdin.readline()
outcome = "unknown"
try:
    buf = bytearray(400 * 1024 * 1024)
    for index in range(0, len(buf), 4096):
        buf[index] = 1
    outcome = "allocated"
except MemoryError:
    outcome = "MemoryError"
except BaseException as exc:
    outcome = type(exc).__name__
print(json.dumps({"memory": outcome}), flush=True)
time.sleep(60)
'''

_CLOSE_CHILD = r'''
import json
import sys
import time

sys.stdin.readline()
print(json.dumps({"ready": True}), flush=True)
time.sleep(60)
'''


def _read_line_with_timeout(stream, timeout: float = 15.0) -> str:
    result: dict[str, object] = {}

    def reader() -> None:
        try:
            result["line"] = stream.readline()
        except BaseException as exc:
            result["error"] = exc

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise AssertionError("child did not reply in time")
    if "error" in result:
        raise result["error"]  # type: ignore[misc]
    return str(result.get("line", ""))


def _windows_child_python() -> str:
    base = getattr(sys, "_base_executable", None)
    if base and Path(base).exists():
        return base
    return sys.executable


def _spawn_child_in_job(job, script: str, *, assign_mode: str = "handle"):
    proc = subprocess.Popen(
        [_windows_child_python(), "-u", "-c", script, str(REPO_ROOT)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        if assign_mode == "pid":
            assigned = job.assign_pid(proc.pid)
        elif assign_mode == "popen":
            assigned = job.assign_process(proc)
        else:
            assigned = job.assign_process(proc._handle)
        if not assigned:
            raise AssertionError("job assignment failed")
        assert proc.stdin is not None
        proc.stdin.write("go\n")
        proc.stdin.flush()
    except BaseException:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        raise
    return proc


def _cleanup_child(proc) -> None:
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_windows_job_blocks_child_process_creation():
    job = sandbox.WindowsJobSandbox(mem_limit_mb=256, active_process_limit=1)
    proc = None
    try:
        assert job.assign_process(0) is False
        assert job.assign_pid(0) is False
        assert job.assign_pid(0x7FFFFFF0) is False
        proc = _spawn_child_in_job(job, _BREAKOUT_CHILD, assign_mode="handle")
        line = _read_line_with_timeout(proc.stdout)
        assert line, f"child produced no output: {proc.stderr.read()!r}"
        data = json.loads(line)
        assert data["in_job"] is True
        assert data["subprocess"] != "started"
        assert data["subprocess"] in ("OSError", "PermissionError")
        assert data["createprocess_ok"] is False
        assert data["createprocess_error"] != 0
    finally:
        job.close()
        if proc is not None:
            _cleanup_child(proc)
            assert proc.poll() is not None


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_windows_job_enforces_memory_limit():
    job = sandbox.WindowsJobSandbox(mem_limit_mb=256, active_process_limit=1)
    proc = None
    try:
        proc = _spawn_child_in_job(job, _MEMORY_CHILD, assign_mode="popen")
        line = _read_line_with_timeout(proc.stdout, timeout=20.0)
        if line:
            data = json.loads(line)
            assert data["memory"] == "MemoryError", data
        else:
            proc.wait(timeout=5)
            assert proc.poll() is not None
            assert proc.returncode != 0
    finally:
        job.close()
        if proc is not None:
            _cleanup_child(proc)


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_windows_job_close_kills_processes_and_leaves_no_orphans():
    job = sandbox.WindowsJobSandbox(mem_limit_mb=256, active_process_limit=1)
    proc = None
    try:
        proc = _spawn_child_in_job(job, _CLOSE_CHILD, assign_mode="pid")
        line = _read_line_with_timeout(proc.stdout)
        assert line
        assert json.loads(line)["ready"] is True
        assert proc.poll() is None
        assert psutil.pid_exists(proc.pid)
        job.close()
        job.close()
        proc.wait(timeout=5)
        assert proc.poll() is not None
        assert not psutil.pid_exists(proc.pid)
        assert job.assign_process(proc._handle) is False
        assert job.assign_pid(proc.pid) is False
    finally:
        job.close()
        if proc is not None:
            _cleanup_child(proc)


# --- Linux sandbox --------------------------------------------------------------------------

_LINUX_CHILD = r'''
import ctypes
import importlib
import json
import os
import sys
import threading

sys.path.insert(0, sys.argv[1])
probe_path = sys.argv[2]

from seam_diff.sandbox import apply_linux_sandbox, detect_active_layers

layers = apply_linux_sandbox(mem_limit_mb=512)
result = {
    "layers": layers,
    "detected": detect_active_layers(applied=layers),
    "detected_no_audit": detect_active_layers(include_audit=False, applied=layers),
}

libc = ctypes.CDLL("libc.so.6", use_errno=True)
libc.open.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
libc.open.restype = ctypes.c_int
libc.close.argtypes = [ctypes.c_int]
libc.close.restype = ctypes.c_int
libc.socket.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
libc.socket.restype = ctypes.c_int
libc.fork.argtypes = []
libc.fork.restype = ctypes.c_int

ctypes.set_errno(0)
fd = libc.open(os.fsencode(probe_path), os.O_WRONLY | os.O_CREAT, 0o600)
open_write_errno = ctypes.get_errno()
result["write_open_fd"] = fd
result["write_open_errno"] = open_write_errno
if fd >= 0:
    libc.close(fd)

ctypes.set_errno(0)
read_fd = libc.open(b"/proc/self/status", os.O_RDONLY, 0)
read_open_errno = ctypes.get_errno()
read_data = b""
if read_fd >= 0:
    read_data = os.read(read_fd, 64)
    libc.close(read_fd)
result["read_open_ok"] = read_fd >= 0 and len(read_data) > 0
result["read_open_errno"] = read_open_errno

ctypes.set_errno(0)
sock = libc.socket(2, 1, 0)
socket_errno = ctypes.get_errno()
result["socket_fd"] = sock
result["socket_errno"] = socket_errno
if sock >= 0:
    libc.close(sock)

ctypes.set_errno(0)
fork_result = libc.fork()
fork_errno = ctypes.get_errno()
if fork_result == 0:
    os._exit(0)
result["fork_result"] = fork_result
result["fork_errno"] = fork_errno

try:
    importlib.import_module("colorsys")
    result["import_ok"] = True
except BaseException as exc:
    result["import_ok"] = False
    result["import_error"] = type(exc).__name__

try:
    import coverage
    import tracemalloc
    tracemalloc.start()
    snapshot = tracemalloc.take_snapshot()
    tracemalloc.stop()
    result["coverage_ok"] = bool(coverage.__version__)
    result["tracemalloc_ok"] = snapshot is not None
except BaseException as exc:
    result["coverage_ok"] = False
    result["tracemalloc_ok"] = False
    result["library_error"] = type(exc).__name__

read_end, write_end = os.pipe()
try:
    os.write(write_end, b"pipe-ok")
    result["pipe_data"] = os.read(read_end, 16).decode()
except BaseException as exc:
    result["pipe_data"] = ""
    result["pipe_error"] = type(exc).__name__
finally:
    os.close(read_end)
    os.close(write_end)

thread_result = []
thread = threading.Thread(target=lambda: thread_result.append("ran"))
try:
    thread.start()
    thread.join(timeout=5)
    result["thread_ok"] = thread_result == ["ran"] and not thread.is_alive()
except BaseException as exc:
    result["thread_ok"] = False
    result["thread_error"] = type(exc).__name__

try:
    os.open(probe_path, os.O_WRONLY | os.O_CREAT, 0o600)
    result["python_open"] = "opened"
except OSError as exc:
    result["python_open_errno"] = exc.errno

result["probe_exists"] = os.path.exists(probe_path)

try:
    buf = bytearray(600 * 1024 * 1024)
    for index in range(0, len(buf), 4096):
        buf[index] = 1
    result["memory"] = "allocated"
except MemoryError:
    result["memory"] = "MemoryError"
except BaseException as exc:
    result["memory"] = type(exc).__name__

print(json.dumps(result), flush=True)
'''


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
def test_linux_sandbox_blocks_breakout_and_keeps_worker_features(tmp_path):
    probe = tmp_path / "seam_sandbox_probe"
    proc = subprocess.run(
        [sys.executable, "-u", "-c", _LINUX_CHILD, str(REPO_ROOT), str(probe)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    layers = set(data["layers"])
    assert {"rlimit", "no_new_privs", "seccomp"}.issubset(layers)
    detected = set(data["detected"])
    assert {"rlimit", "no_new_privs", "seccomp", "audit_hook"}.issubset(detected)
    assert "audit_hook" not in data["detected_no_audit"]
    assert data["write_open_fd"] == -1
    assert data["write_open_errno"] == errno.EPERM
    assert data["read_open_ok"] is True
    assert data["read_open_errno"] == 0
    assert data["socket_fd"] == -1
    assert data["socket_errno"] == errno.EPERM
    assert data["fork_result"] == -1
    assert data["fork_errno"] == errno.EPERM
    assert data["import_ok"] is True
    assert data["coverage_ok"] is True
    assert data["tracemalloc_ok"] is True
    assert data["pipe_data"] == "pipe-ok"
    assert data["thread_ok"] is True
    assert data["python_open_errno"] == errno.EPERM
    assert data["probe_exists"] is False
    assert data["memory"] == "MemoryError"
    assert not probe.exists()


# --- end-to-end WorkerHandle / WorkerPool sandboxing ----------------------------------------

ENV_REPORT_SRC = textwrap.dedent(
    """\
    import os


    def env_report():
        return (
            os.environ.get("FIREWORKS_API_KEY"),
            os.environ.get("GITHUB_TOKEN"),
            os.environ.get("AWS_SECRET_ACCESS_KEY"),
            os.environ.get("TEMP"),
            os.environ.get("TMP"),
        )
    """
)

CTYPES_WIN_SPAWN_SRC = textwrap.dedent(
    """\
    import ctypes


    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_uint32),
            ("lpReserved", ctypes.c_wchar_p),
            ("lpDesktop", ctypes.c_wchar_p),
            ("lpTitle", ctypes.c_wchar_p),
            ("dwX", ctypes.c_uint32),
            ("dwY", ctypes.c_uint32),
            ("dwXSize", ctypes.c_uint32),
            ("dwYSize", ctypes.c_uint32),
            ("dwXCountChars", ctypes.c_uint32),
            ("dwYCountChars", ctypes.c_uint32),
            ("dwFillAttribute", ctypes.c_uint32),
            ("dwFlags", ctypes.c_uint32),
            ("wShowWindow", ctypes.c_uint16),
            ("cbReserved2", ctypes.c_uint16),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", ctypes.c_void_p),
            ("hStdOutput", ctypes.c_void_p),
            ("hStdError", ctypes.c_void_p),
        ]


    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", ctypes.c_void_p),
            ("hThread", ctypes.c_void_p),
            ("dwProcessId", ctypes.c_uint32),
            ("dwThreadId", ctypes.c_uint32),
        ]


    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateProcessW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    _kernel32.CreateProcessW.restype = ctypes.c_int
    _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    _kernel32.CloseHandle.restype = ctypes.c_int


    def raw_create_process():
        startup = STARTUPINFOW()
        startup.cb = ctypes.sizeof(STARTUPINFOW)
        info = PROCESS_INFORMATION()
        command = ctypes.create_unicode_buffer("cmd.exe /c exit 0")
        ctypes.set_last_error(0)
        ok = _kernel32.CreateProcessW(
            None,
            command,
            None,
            None,
            0,
            0,
            None,
            None,
            ctypes.byref(startup),
            ctypes.byref(info),
        )
        error = ctypes.get_last_error()
        if ok:
            _kernel32.CloseHandle(info.hThread)
            _kernel32.CloseHandle(info.hProcess)
        return (bool(ok), int(error))


    def plain(x):
        return x + 1
    """
)

CTYPES_LINUX_SPAWN_SRC = textwrap.dedent(
    """\
    import ctypes
    import os

    _libc = ctypes.CDLL("libc.so.6", use_errno=True)
    _libc.fork.argtypes = []
    _libc.fork.restype = ctypes.c_int
    _libc.socket.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
    _libc.socket.restype = ctypes.c_int
    _libc.open.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
    _libc.open.restype = ctypes.c_int


    def raw_breakout(path):
        out = []
        ctypes.set_errno(0)
        fork_result = int(_libc.fork())
        out.append(fork_result)
        out.append(int(ctypes.get_errno()))
        if fork_result == 0:
            os._exit(0)
        ctypes.set_errno(0)
        sock = int(_libc.socket(2, 1, 0))
        out.append(sock)
        out.append(int(ctypes.get_errno()))
        ctypes.set_errno(0)
        fd = int(_libc.open(os.fsencode(path), 1 | 64, 384))
        out.append(fd)
        out.append(int(ctypes.get_errno()))
        return tuple(out)


    def plain(x):
        return x + 1
    """
)

MEMORY_BOMB_SRC = textwrap.dedent(
    """\
    def bomb():
        buf = bytearray(400 * 1024 * 1024)
        for index in range(0, len(buf), 4096):
            buf[index] = 1
        return len(buf)


    def plain(x):
        return x + 1
    """
)

COV_TARGET_SRC = textwrap.dedent(
    """\
    def f(x):
        if x > 0:
            return 1
        return 0
    """
)


def _nf_text(node):
    return None if node[0] == "none" else node[2]


def test_worker_pool_reports_os_sandbox_layers_and_strips_secrets(tmp_path, monkeypatch):
    root = tmp_path / "work"
    root.mkdir()
    (root / "envmod.py").write_text(ENV_REPORT_SRC, encoding="utf-8")
    monkeypatch.setenv("FIREWORKS_API_KEY", "fw-fake-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-fake-token")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-fake-secret")
    temp_value = None
    with WorkerPool(root, root) as pool:
        for handle in (pool.old, pool.new, pool.old2):
            assert "audit_hook" in handle.sandbox_layers
        if os.name == "nt":
            assert "job_object" in pool.old.sandbox_layers
        else:
            assert {"seccomp", "rlimit", "no_new_privs"}.issubset(pool.old.sandbox_layers)
        obs = pool.old.call("envmod", "env_report", (), {}, 1, 10.0)
        assert obs.kind == "return"
        children = obs.value_nf[2]
        assert [_nf_text(child) for child in children[:3]] == [None, None, None]
        temp_value = _nf_text(children[3])
        tmp_value = _nf_text(children[4])
        assert temp_value and tmp_value
        assert temp_value == tmp_value
        assert Path(temp_value).is_dir()
        assert Path(temp_value).name.startswith("seam-w-old-")
        assert temp_value == pool.old._temp_dir
    assert temp_value is not None
    assert not Path(temp_value).exists()


def test_worker_blocks_ctypes_process_spawn_at_os_level(tmp_path):
    if os.name != "nt" and not sys.platform.startswith("linux"):
        pytest.skip("OS sandbox is available on Windows and Linux only")
    root = tmp_path / "work"
    root.mkdir()
    if os.name == "nt":
        (root / "ctypes_spawn.py").write_text(CTYPES_WIN_SPAWN_SRC, encoding="utf-8")
        with WorkerPool(root, root) as pool:
            handle = pool.old
            assert handle.load("ctypes_spawn", "raw_create_process").ok
            obs = handle.call("ctypes_spawn", "raw_create_process", (), {}, 1, 15.0)
            assert obs.kind == "return"
            children = obs.value_nf[2]
            assert children[0][2] is False
            assert children[1][2] != 0
            obs2 = handle.call("ctypes_spawn", "plain", (41,), {}, 1, 10.0)
            assert obs2.kind == "return"
            assert obs2.value_nf == normalize(42)
    else:
        probe = tmp_path / "seam_sandbox_probe"
        (root / "ctypes_spawn.py").write_text(CTYPES_LINUX_SPAWN_SRC, encoding="utf-8")
        with WorkerPool(root, root) as pool:
            handle = pool.old
            assert handle.load("ctypes_spawn", "raw_breakout").ok
            obs = handle.call("ctypes_spawn", "raw_breakout", (str(probe),), {}, 1, 15.0)
            assert obs.kind == "return"
            values = [child[2] for child in obs.value_nf[2]]
            assert values == [-1, errno.EPERM, -1, errno.EPERM, -1, errno.EPERM]
            assert not probe.exists()
            obs2 = handle.call("ctypes_spawn", "plain", (41,), {}, 1, 10.0)
            assert obs2.kind == "return"
            assert obs2.value_nf == normalize(42)


def test_worker_memory_bomb_recovers_cleanly_with_zero_orphans(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    (root / "memmod.py").write_text(MEMORY_BOMB_SRC, encoding="utf-8")
    handle = WorkerHandle(root, side="old", hash_seed="1", mem_limit_mb=256)
    handle.start()
    try:
        assert handle.load("memmod", "bomb").ok
        assert handle.load("memmod", "plain").ok
        obs = handle.call("memmod", "bomb", (), {}, 1, timeout_s=60.0)
        assert obs.kind in ("raise", "crash")
        obs2 = handle.call("memmod", "plain", (41,), {}, 1, timeout_s=10.0)
        assert obs2.kind == "return"
        assert obs2.value_nf == normalize(42)
    finally:
        handle.close()
    for pid in handle.pids:
        assert not psutil.pid_exists(pid)


def test_coverage_and_profile_work_in_sandboxed_worker(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    (root / "covmod.py").write_text(COV_TARGET_SRC, encoding="utf-8")
    with WorkerPool(root, root) as pool:
        handle = pool.old
        assert handle.load("covmod", "f").ok
        handle.cov_start("covmod")
        obs = handle.call("covmod", "f", (1,), {}, 1, 5.0)
        assert obs.kind == "return"
        stats = handle.cov_stop("covmod", Span(1, 4))
        assert stats.branch_pct == 50.0
        assert stats.arcs_total == 2
        assert stats.arcs_hit == 1
        prof = handle.profile("covmod", "f", (1,), {}, 1, 5.0)
        assert prof.kind == "return"
        assert prof.opcodes > 0
        assert prof.repeats_run >= 1

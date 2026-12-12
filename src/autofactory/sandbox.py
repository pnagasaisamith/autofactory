"""Run generated code in an isolated, disposable, low-privilege subprocess.

What this provides (and what it does not; no Docker on this machine):
  + runs in a throw-away copy of the package in its own temp directory (cwd), nothing else is writable by design
  + scrubbed environment: no inherited API keys, tokens, or user profile variables
  + Windows Job Object: process memory cap, active-process cap, job CPU-time cap, kill-the-whole-tree on timeout,
    and kill-on-close so nothing outlives the run
  + `python -E -s -B`: ignores PYTHON* env vars and the user site directory, writes no bytecode
  - NOT a network sandbox: outbound connections are not blocked. Generated code is scanned for network and process
    APIs before it runs (see agents/testing.py), but a container or WSL2 would be stronger. Listed as a known risk.
  - NOT a filesystem sandbox: the process runs as the same Windows user and can read files that user can read.
Fails closed: if the limits cannot be applied, nothing is run.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

MAX_OUTPUT = 200_000


class SandboxUnavailable(RuntimeError):
    """The isolation limits could not be applied, so nothing was run."""


@dataclass
class SandboxResult:
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool
    seconds: float
    limits: dict = field(default_factory=dict)


def scrubbed_env(tmp: Path) -> dict[str, str]:
    env = {
        "PATH": str(Path(sys.executable).parent),
        "TEMP": str(tmp),
        "TMP": str(tmp),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")  # required for sockets
    return env


def _tail(path: Path) -> str:
    data = path.read_bytes()[-MAX_OUTPUT:] if path.exists() else b""
    return data.decode("utf-8", errors="replace")


def run_python(
    args: list[str],
    cwd: Path,
    timeout_s: float = 120.0,
    memory_mb: int = 1024,
    max_processes: int = 8,
    cpu_seconds: int = 300,
) -> SandboxResult:
    """Run `python -E -s -B <args>` in `cwd` under limits. `cwd` should be a disposable copy."""
    cwd = Path(cwd).resolve()
    tmp = cwd / ".sandbox_tmp"
    tmp.mkdir(exist_ok=True)
    out_f, err_f = cwd / ".stdout.txt", cwd / ".stderr.txt"
    limits = {"timeout_s": timeout_s, "memory_mb": memory_mb, "max_processes": max_processes, "cpu_seconds": cpu_seconds,
              "env": "scrubbed", "network": "NOT restricted", "mechanism": "windows-job-object" if os.name == "nt" else "rlimit"}
    argv = [sys.executable, "-E", "-s", "-B", *args]
    start = time.monotonic()
    with open(out_f, "wb") as so, open(err_f, "wb") as se:
        if os.name == "nt":
            job = _Job(memory_mb, max_processes, cpu_seconds)
            try:
                proc = subprocess.Popen(argv, cwd=cwd, env=scrubbed_env(tmp), stdout=so, stderr=se, stdin=subprocess.DEVNULL)
                try:
                    job.assign(proc)
                except Exception as e:
                    proc.kill()
                    raise SandboxUnavailable(f"could not attach process to job object: {e}") from e
                timed_out = False
                try:
                    proc.wait(timeout_s)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    job.terminate()
                    proc.wait(10)
            finally:
                job.close()  # KILL_ON_JOB_CLOSE: nothing survives the run
        else:  # pragma: no cover - not exercised on this Windows machine
            import resource
            import signal

            def limit():
                os.setsid()
                resource.setrlimit(resource.RLIMIT_AS, (memory_mb << 20, memory_mb << 20))
                resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
                resource.setrlimit(resource.RLIMIT_NPROC, (max_processes * 4, max_processes * 4))

            proc = subprocess.Popen(argv, cwd=cwd, env=scrubbed_env(tmp), stdout=so, stderr=se, stdin=subprocess.DEVNULL, preexec_fn=limit)
            timed_out = False
            try:
                proc.wait(timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(10)
    return SandboxResult(None if timed_out else proc.returncode, _tail(out_f), _tail(err_f), timed_out, time.monotonic() - start, limits)


class _Job:
    """Windows Job Object wrapper (ctypes). Raises SandboxUnavailable if limits cannot be set."""

    def __init__(self, memory_mb: int, max_processes: int, cpu_seconds: int):
        import ctypes
        from ctypes import wintypes as wt

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in ("r_ops", "w_ops", "o_ops", "r_bytes", "w_bytes", "o_bytes")]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wt.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wt.DWORD), ("Affinity", ctypes.c_size_t), ("PriorityClass", wt.DWORD), ("SchedulingClass", wt.DWORD)]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype = wt.HANDLE
        k.CreateJobObjectW.argtypes = [wt.LPVOID, wt.LPCWSTR]
        k.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD]
        k.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
        k.TerminateJobObject.argtypes = [wt.HANDLE, wt.UINT]
        k.CloseHandle.argtypes = [wt.HANDLE]
        self._k = k
        self._h = k.CreateJobObjectW(None, None)
        if not self._h:
            raise SandboxUnavailable(f"CreateJobObject failed ({ctypes.get_last_error()})")
        info = EXTENDED()
        # 0x4 job time, 0x8 active processes, 0x100 per-process memory, 0x2000 kill on close
        info.BasicLimitInformation.LimitFlags = 0x4 | 0x8 | 0x100 | 0x2000
        info.BasicLimitInformation.PerJobUserTimeLimit = cpu_seconds * 10_000_000
        info.BasicLimitInformation.ActiveProcessLimit = max_processes
        info.ProcessMemoryLimit = memory_mb << 20
        if not k.SetInformationJobObject(self._h, 9, ctypes.byref(info), ctypes.sizeof(info)):
            err = ctypes.get_last_error()
            k.CloseHandle(self._h)
            self._h = None
            raise SandboxUnavailable(f"SetInformationJobObject failed ({err})")

    def assign(self, proc: subprocess.Popen) -> None:
        import ctypes

        if not self._k.AssignProcessToJobObject(self._h, int(proc._handle)):  # type: ignore[attr-defined]
            raise OSError(f"AssignProcessToJobObject failed ({ctypes.get_last_error()})")

    def terminate(self) -> None:
        if self._h:
            self._k.TerminateJobObject(self._h, 1)

    def close(self) -> None:
        if self._h:
            self._k.CloseHandle(self._h)
            self._h = None

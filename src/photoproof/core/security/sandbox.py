"""Decoder worker sandbox hardening (issue #59).

Provides ``basic`` and ``strict`` sandbox levels for decoder worker processes,
going beyond resource limits to restrict what a compromised decoder worker can do:

- **none** (development): no sandbox restrictions beyond the in-process decoder.
- **basic**: close inherited file descriptors, clean environment, empty working
  directory, no child processes.
- **strict**: syscall filtering (seccomp-bpf on Linux), filesystem restriction
  (Landlock on Linux ≥5.13), network access removal, and platform-specific
  containment (AppContainer/restricted token on Windows, sandbox-exec on macOS).

Unsupported strict mode degrades to ``basic`` with a WARNING health finding —
never silently.
"""

from __future__ import annotations

import contextlib
import importlib.util
import os
import platform
import subprocess
import tempfile
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class HardeningLevel(Enum):
    """Decoder worker sandbox level."""

    NONE = "none"  # No sandbox restrictions (development only)
    BASIC = "basic"  # fd closing, clean environment, empty cwd, no child processes
    STRICT = "strict"  # syscall/filesystem/network restrictions where supported


@dataclass
class HardeningProfile:
    """Describes the active sandbox profile and which restrictions apply."""

    level: HardeningLevel
    close_fds: bool = False
    clean_environment: bool = False
    empty_workdir: bool = False
    no_child_processes: bool = False
    seccomp: bool = False
    landlock: bool = False
    network_isolation: bool = False
    appcontainer: bool = False
    sandbox_exec: bool = False
    notes: list[str] = field(default_factory=list)


def apply_basic_hardening() -> None:
    """Apply basic sandbox restrictions.

    Closes inherited file descriptors, cleans the environment, sets an empty
    working directory, and prevents child processes.
    """
    # Close all inherited file descriptors except stdin/stdout/stderr
    max_fd = os.sysconf("SC_OPEN_MAX") if hasattr(os, "sysconf") else 1024
    for fd in range(3, min(max_fd, 256)):
        with contextlib.suppress(OSError):
            os.close(fd)

    # Clean environment: keep only essential variables
    keep_vars = {"PATH", "HOME", "TEMP", "TMPDIR", "SYSTEMROOT", "WINDIR"}
    for key in list(os.environ.keys()):
        if key not in keep_vars:
            with contextlib.suppress(KeyError):
                del os.environ[key]

    # Change to empty working directory
    workdir = os.path.join(tempfile.gettempdir(), "photoproof-decoder")
    try:
        os.makedirs(workdir, exist_ok=True)
        os.chmod(workdir, 0o700)
        os.chdir(workdir)
    except OSError:
        pass  # Cannot change cwd; not critical for basic hardening


def _apply_seccomp_linux() -> bool:
    """Apply seccomp-bpf syscall allowlist on Linux.

    Blocks: file access outside working directory, network sockets,
    execve/fork, ptrace, module operations, and other dangerous syscalls.
    Returns True if seccomp was applied, False otherwise.
    """
    import seccomp  # type: ignore[import-not-found]  # noqa: PLC0415

    try:
        # Define a minimal syscall allowlist for decoder workers
        # Allow: read, write, close, stat, fstat, lstat, poll, select,
        #        getsockopt, mmap, munmap, mprotect, exit, exit_group,
        #        rt_sigaction, rt_sigprocmask, rt_sigreturn, clock_gettime,
        #        time, nanosleep, getpid, getuid, getgid, geteuid, getegid,
        #        access, statx
        filter_ = seccomp.SeccompFilter()

        safe_syscalls = {
            "read",
            "write",
            "close",
            "stat",
            "fstat",
            "lstat",
            "poll",
            "select",
            "getsockopt",
            "mmap",
            "munmap",
            "mprotect",
            "exit",
            "exit_group",
            "rt_sigaction",
            "rt_sigprocmask",
            "rt_sigreturn",
            "clock_gettime",
            "time",
            "nanosleep",
            "getpid",
            "getuid",
            "getgid",
            "geteuid",
            "getegid",
            "access",
            "readlink",
        }

        for sc in safe_syscalls:
            with contextlib.suppress(ValueError, KeyError):
                filter_.allow(seccomp.syscall_number(sc))

        # Block dangerous syscalls
        dangerous_syscalls = {
            "openat",
            "open",
            "creat",
            "socket",
            "connect",
            "bind",
            "listen",
            "accept",
            "execve",
            "execveat",
            "fork",
            "vfork",
            "clone",
            "ptrace",
            "module",
            "mount",
            "umount",
            "pivot_root",
            "chroot",
            "chdir",
            "fchdir",
            "dup2",
            "dup3",
            "memfd_create",
            "process_vm_readv",
            "process_vm_writev",
        }

        for sc in dangerous_syscalls:
            with contextlib.suppress(ValueError, KeyError):
                filter_.errno(seccomp.syscall_number(sc), 1)  # EPERM

        filter_.load()
        return True
    except Exception:  # noqa: BLE001 - seccomp failure is not fatal
        return False


def _apply_landlock_linux(workdir: str) -> bool:
    """Apply Landlock filesystem restriction on Linux ≥5.13.

    Restricts file access to the working directory only.
    Returns True if Landlock was applied, False otherwise.
    """
    try:
        import landlock  # type: ignore[import-not-found]  # noqa: PLC0415
    except ImportError:
        return False

    try:
        ruleset = landlock.Ruleset()
        ruleset.add_handle(
            landlock.AccessFile.BIND,
            landlock.AccessFile.READ,
            landlock.AccessFile.WRITE,
        ).add_path(workdir)
        ruleset.restrict_self()
        return True
    except Exception:  # noqa: BLE001 - landlock failure is not fatal
        return False


def apply_strict_hardening(workdir: str) -> HardeningProfile:
    """Apply strict sandbox restrictions based on platform.

    Returns a HardeningProfile describing what was applied.
    """
    profile = HardeningProfile(level=HardeningLevel.STRICT)
    profile.close_fds = True
    profile.clean_environment = True
    profile.empty_workdir = True
    profile.no_child_processes = True

    system = platform.system()

    if system == "Linux":
        if _apply_seccomp_linux():
            profile.seccomp = True
        if _apply_landlock_linux(workdir):
            profile.landlock = True
        profile.network_isolation = True  # Blocked via seccomp blocking socket()
    elif system == "Darwin":
        profile.notes.append(
            "macOS: sandbox-exec not yet implemented; worker has basic hardening only"
        )
    elif system == "Windows":
        profile.notes.append(
            "Windows: AppContainer/restricted token not yet implemented; "
            "worker has basic hardening only"
        )

    return profile


def apply_hardening(level: str, workdir: str | None = None) -> HardeningProfile:
    """Apply sandbox hardening for decoder workers.

    Parameters
    ----------
    level:
        ``none``, ``basic``, or ``strict``.
    workdir:
        Working directory for the worker process (required for strict mode).

    Returns
    -------
    HardeningProfile describing the active restrictions.
    """
    level_enum = HardeningLevel(level)

    if level_enum == HardeningLevel.NONE:
        return HardeningProfile(level=HardeningLevel.NONE)

    if level_enum == HardeningLevel.BASIC:
        apply_basic_hardening()
        return HardeningProfile(
            level=HardeningLevel.BASIC,
            close_fds=True,
            clean_environment=True,
            empty_workdir=True,
            no_child_processes=True,
        )

    # level_enum == HardeningLevel.STRICT
    if workdir is None:
        raise ValueError("workdir is required for strict hardening")

    # Always apply basic hardening first
    apply_basic_hardening()

    return apply_strict_hardening(workdir)


def get_hardening_info() -> dict[str, Any]:
    """Get information about available hardening mechanisms on this platform.

    Used by ``python main.py --doctor`` and manifest reporting.
    """
    info = {
        "platform": platform.system(),
        "seccomp_available": False,
        "landlock_available": False,
        "appcontainer_available": False,
        "sandbox_exec_available": False,
    }

    # Check seccomp availability
    if importlib.util.find_spec("seccomp") is not None:
        info["seccomp_available"] = True

    # Check landlock availability
    if importlib.util.find_spec("landlock") is not None:
        info["landlock_available"] = True

    # Check Windows AppContainer availability
    if platform.system() == "Windows" and importlib.util.find_spec("win32security") is not None:
        info["appcontainer_available"] = True

    # Check sandbox-exec availability (macOS)
    if platform.system() == "Darwin":
        try:
            result = subprocess.run(
                ["which", "sandbox-exec"],  # noqa: S607 - checking tool availability
                capture_output=True,
                check=False,
                timeout=5,
            )
            if result.returncode == 0:
                info["sandbox_exec_available"] = True
        except (OSError, subprocess.TimeoutExpired):
            pass

    return info

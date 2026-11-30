"""Startup probe and thin syscall wrappers (R22). Linux only; x86_64 and aarch64 only.

The runtime refuses to start elsewhere (`require_supported`). Two optional kernel features are probed by
behavior, not by version number:
  * openat2 with RESOLVE_BENEATH (scope "kernel" mode). The probe checks that `..` and an upward symlink are refused
    with EXDEV, so a kernel or sandbox that returns success for them is reported unavailable.
  * renameat2 with RENAME_NOREPLACE (rename mode "atomic"). The probe checks that renaming onto an existing file
    fails with EEXIST. The probe runs in a temporary directory; a file system with different support (for example
    the scope's own mount) is not covered, so executors must still handle EINVAL at the time of the rename.

Syscall numbers (per architecture, from the kernel's syscall tables):
  x86_64   openat2 437, renameat2 316   (both observed working on Linux 5.19 and 6.1)
  aarch64  openat2 437, renameat2 276   (generic table; NOT probed on real aarch64 hardware in this repository)
Name note: this module is `bones.platform`; it never imports the standard-library `platform`.
"""
from __future__ import annotations

import ctypes
import errno
import functools
import os
import sys
import tempfile
from dataclasses import dataclass

from .errors import UnsupportedPlatform

SUPPORTED_ARCHES = ("x86_64", "aarch64")
SYSCALLS = {
    "x86_64": {"openat2": 437, "renameat2": 316},
    "aarch64": {"openat2": 437, "renameat2": 276},
}
RESOLVE_NO_MAGICLINKS = 0x02
RESOLVE_BENEATH = 0x08
RENAME_NOREPLACE = 1
OPEN_PATH_FLAGS = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC


def machine() -> str:
    return os.uname().machine


def require_supported() -> None:
    """Refuse to run on anything but Linux on x86_64 or aarch64 (R22)."""
    if not sys.platform.startswith("linux"):
        raise UnsupportedPlatform(f"BONES guarantees are Linux-only; this system is {sys.platform!r}")
    if machine() not in SUPPORTED_ARCHES:
        raise UnsupportedPlatform(f"unsupported architecture {machine()!r}; supported: {', '.join(SUPPORTED_ARCHES)}")


@functools.lru_cache(maxsize=1)
def _libc() -> ctypes.CDLL:
    return ctypes.CDLL(None, use_errno=True)


def _syscall(name: str, *args) -> int:
    number = SYSCALLS[machine()][name]
    libc = _libc()
    while True:
        ctypes.set_errno(0)
        result = libc.syscall(ctypes.c_long(number), *args)
        if result == -1:
            code = ctypes.get_errno()
            if code == errno.EINTR:
                continue
            raise OSError(code, os.strerror(code))
        return result


class _OpenHow(ctypes.Structure):
    _fields_ = [("flags", ctypes.c_uint64), ("mode", ctypes.c_uint64), ("resolve", ctypes.c_uint64)]


def _path_bytes(path: str) -> bytes:
    raw = os.fsencode(path)
    if b"\x00" in raw:
        raise ValueError("embedded NUL byte")
    return raw


def openat2(dirfd: int, path: str, flags: int, resolve: int = 0, mode: int = 0) -> int:
    """openat2(2). Returns a new file descriptor; raises OSError."""
    how = _OpenHow(flags, mode, resolve)
    return _syscall("openat2", ctypes.c_long(dirfd), ctypes.c_char_p(_path_bytes(path)),
                    ctypes.c_void_p(ctypes.addressof(how)), ctypes.c_size_t(ctypes.sizeof(how)))


def renameat2(old_dirfd: int, old: str, new_dirfd: int, new: str, flags: int = 0) -> None:
    """renameat2(2). With RENAME_NOREPLACE it fails with EEXIST if `new` exists. Raises OSError."""
    _syscall("renameat2", ctypes.c_long(old_dirfd), ctypes.c_char_p(_path_bytes(old)),
             ctypes.c_long(new_dirfd), ctypes.c_char_p(_path_bytes(new)), ctypes.c_long(flags))


def probe_openat2() -> bool:
    """True only if openat2 works AND RESOLVE_BENEATH really refuses `..` and an upward symlink (EXDEV)."""
    try:
        with tempfile.TemporaryDirectory(prefix="bones-probe-") as tmp:
            os.mkdir(os.path.join(tmp, "sub"))
            os.symlink("..", os.path.join(tmp, "sub", "up"))
            outer = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            inner = os.open(os.path.join(tmp, "sub"), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                os.close(openat2(outer, "sub", OPEN_PATH_FLAGS, RESOLVE_BENEATH | RESOLVE_NO_MAGICLINKS))
                for escape in ("..", "up/"):
                    try:
                        os.close(openat2(inner, escape, OPEN_PATH_FLAGS, RESOLVE_BENEATH | RESOLVE_NO_MAGICLINKS))
                        return False  # the kernel let a path climb out: do not trust this mode
                    except OSError as exc:
                        if exc.errno != errno.EXDEV:
                            return False
                return True
            finally:
                os.close(outer)
                os.close(inner)
    except (OSError, KeyError, AttributeError, ValueError):
        return False


def probe_renameat2(directory: str | None = None) -> bool:
    """True only if renameat2(RENAME_NOREPLACE) refuses to overwrite (EEXIST) and renames when the target is free.
    Works in `directory` if given (a scratch directory you own), otherwise in a fresh temporary directory."""
    try:
        with tempfile.TemporaryDirectory(prefix="bones-probe-", dir=directory) as tmp:
            for name in ("a", "b"):
                with open(os.path.join(tmp, name), "w") as handle:
                    handle.write(name)
            dirfd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                try:
                    renameat2(dirfd, "a", dirfd, "b", RENAME_NOREPLACE)
                    return False  # overwrote an existing file: the flag is not honoured
                except OSError as exc:
                    if exc.errno != errno.EEXIST:
                        return False
                renameat2(dirfd, "a", dirfd, "c", RENAME_NOREPLACE)
                return os.path.exists(os.path.join(tmp, "c")) and not os.path.exists(os.path.join(tmp, "a"))
            finally:
                os.close(dirfd)
    except (OSError, KeyError, AttributeError, ValueError):
        return False


@dataclass(frozen=True)
class Capabilities:
    system: str
    machine: str
    openat2: bool
    renameat2: bool

    @property
    def scope_mode(self) -> str:
        """The strongest scope mode available: "kernel" or "fdwalk" (the journal records which was used)."""
        return "kernel" if self.openat2 else "fdwalk"

    @property
    def rename_mode(self) -> str:
        """"atomic" when renameat2(RENAME_NOREPLACE) works. Otherwise "locked": the executor checks and renames under a
        per-scope lock, which is not atomic against writers outside the runtime (R22). The `link`+`unlink` variant
        for regular files is an executor decision and is not reported here."""
        return "atomic" if self.renameat2 else "locked"

    def describe(self) -> str:
        return (f"{self.system} {self.machine}: scope mode {self.scope_mode} (openat2 {'yes' if self.openat2 else 'no'}), "
                f"rename mode {self.rename_mode}. Guarantees are Linux-only.")


@functools.lru_cache(maxsize=1)
def probe() -> Capabilities:
    """Probe once per process. Raises UnsupportedPlatform on non-Linux or unsupported architectures."""
    require_supported()
    return Capabilities(system=sys.platform, machine=machine(), openat2=probe_openat2(), renameat2=probe_renameat2())


def kernel_mode_available() -> bool:
    """True when the openat2 scope mode can be used. False (never an exception) on unsupported systems."""
    try:
        return probe().openat2
    except UnsupportedPlatform:
        return False

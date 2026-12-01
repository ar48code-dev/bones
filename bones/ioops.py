"""The only place that touches the disk (design: "all side effects go through ioops.Ops").

`Ops` is the real implementation. T7b adds `CrashSimOps`, which implements the same methods over an in-memory disk model
so tests can stop at operation k and rebuild a post-crash disk. Anything that must survive a crash goes through these
methods in the order the design prescribes (write, fsync, then rename, then fsync of the directory).

This file grows with the tasks: T4 needs the journal methods below; T5 and T6 add vault and file-tree methods.
Standard library only.
"""
from __future__ import annotations

import fcntl
import os

from .errors import Conflict

_FILE_MODE = 0o600
_DIR_MODE = 0o700


class Ops:
    # --- generic -------------------------------------------------------------------------------------------------
    def makedirs(self, path: str, mode: int = _DIR_MODE) -> None:
        os.makedirs(path, mode=mode, exist_ok=True)

    def read_file(self, path: str) -> bytes | None:
        """The whole file, or None when it does not exist. Never follows a symlink at the final component."""
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return None
        try:
            chunks = []
            while True:
                block = os.read(fd, 1 << 20)
                if not block:
                    return b"".join(chunks)
                chunks.append(block)
        finally:
            os.close(fd)

    def fsync(self, fd: int) -> None:
        os.fsync(fd)

    def fsync_dir(self, path: str) -> None:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def close(self, fd: int) -> None:
        os.close(fd)

    # --- append-only, single-writer files (the journal) ------------------------------------------------------------
    def open_append_locked(self, path: str) -> int:
        """Open (creating if needed) for append and take an exclusive lock. A second opener gets Conflict.
        When the file is created, the directory is fsynced so the name itself is durable."""
        created = False
        try:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, _FILE_MODE)
            created = True
        except FileExistsError:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise Conflict(f"{path} is open in another journal (only one writer at a time)", path=path) from None
        if created:
            self.fsync_dir(os.path.dirname(path) or ".")
        return fd

    def append(self, fd: int, data: bytes) -> None:
        """Write all of `data` (one logical record). Raises OSError on failure; the file may then hold a partial record."""
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]

    def truncate(self, fd: int, size: int) -> None:
        os.ftruncate(fd, size)

    # --- atomic replace (the anchor) ---------------------------------------------------------------------------------
    def write_atomic(self, path: str, data: bytes) -> None:
        """Replace `path` with `data` so that a crash leaves the old content or the new, never a mixture."""
        tmp = path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, _FILE_MODE)
        try:
            self.append(fd, data)
            self.fsync(fd)
        finally:
            os.close(fd)
        os.rename(tmp, path)
        self.fsync_dir(os.path.dirname(path) or ".")

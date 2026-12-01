"""The only place that touches the disk (design: "all side effects go through ioops.Ops").

`Ops` is the real implementation. T7b adds `CrashSimOps`, which implements the same methods over an in-memory disk model
so tests can stop at operation k and rebuild a post-crash disk. Anything that must survive a crash goes through these
methods in the order the design prescribes (write, fsync, then rename, then fsync of the directory).

This file grows with the tasks: T4 needs the journal methods below; T5 and T6 add vault and file-tree methods.
Standard library only.
"""
from __future__ import annotations

import errno
import fcntl
import hashlib
import os
import stat

from .errors import Conflict

_FILE_MODE = 0o600
_DIR_MODE = 0o700


def _open_exact(path: str, flags: int, mode: int, dir_fd: int | None = None) -> int:
    """os.open that creates the file with exactly `mode`, whatever the umask, from the moment it exists. (Creating with a mode and
    chmod-ing afterwards leaves a window in which a crash leaves a file the next start cannot write: found by P5 under umask 0o222.)"""
    old = os.umask(0)
    try:
        return os.open(path, flags, mode, dir_fd=dir_fd)
    finally:
        os.umask(old)


class Ops:
    # --- generic -------------------------------------------------------------------------------------------------
    def makedirs(self, path: str, mode: int = _DIR_MODE) -> None:
        """Create `path` and any missing parents, each with exactly `mode` (the umask must not make the runtime's own state
        folders unwritable: found by property P1 with umask 0o222)."""
        missing, here = [], path
        while not os.path.isdir(here):
            missing.append(here)
            parent = os.path.dirname(here)
            if parent == here:
                break
            here = parent
        for folder in reversed(missing):
            try:
                self.mkdir_path(folder, mode)
            except FileExistsError:
                continue
            self.chmod_path(folder, mode)

    def mkdir_path(self, path: str, mode: int) -> None:
        os.mkdir(path, mode)

    def chmod_path(self, path: str, mode: int) -> None:
        os.chmod(path, mode)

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
            fd = _open_exact(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, _FILE_MODE)
            created = True
        except FileExistsError:
            try:
                fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC)
            except PermissionError:  # a file of ours that an interrupted older start left read-only: we own it, so make it writable
                os.chmod(path, _FILE_MODE)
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

    # --- directory-fd operations (vault and engine) ---------------------------------------------------------------------
    # Every name below is resolved relative to a directory fd with O_NOFOLLOW, so a symlink swapped in by another process
    # fails the operation instead of redirecting it. Mutating methods are the crash-injection points of T7b.
    def open_dir(self, path: str) -> int:
        return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)

    def open_dir_at(self, dir_fd: int, name: str) -> int:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)

    def listdir(self, dir_fd: int) -> list[str]:
        with os.scandir(dir_fd) as it:
            return sorted(entry.name for entry in it)

    def lstat_at(self, dir_fd: int, name: str) -> os.stat_result:
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False)

    def readlink_at(self, dir_fd: int, name: str) -> str:
        return os.readlink(name, dir_fd=dir_fd)

    def open_read_at(self, dir_fd: int, name: str) -> int:
        return os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)

    def read_chunk(self, fd: int, size: int = 1 << 20) -> bytes:
        return os.read(fd, size)

    def statvfs(self, fd: int) -> os.statvfs_result:
        return os.fstatvfs(fd)

    def mkdir_at(self, dir_fd: int, name: str, mode: int = 0o777) -> None:
        os.mkdir(name, mode, dir_fd=dir_fd)

    def mkdir_exact_at(self, dir_fd: int, name: str, mode: int) -> None:
        """mkdir with exactly `mode`, ignoring the umask. For the runtime's own folders (vault, restore); a plan's `mkdir`
        action uses mkdir_at, because its result is predicted with the umask."""
        self.mkdir_at(dir_fd, name, mode)
        self.chmod_at(dir_fd, name, mode)

    def symlink_at(self, target: str, dir_fd: int, name: str) -> None:
        os.symlink(target, name, dir_fd=dir_fd)

    def create_at(self, dir_fd: int, name: str, mode: int = _FILE_MODE) -> int:
        """Create a NEW file (fails if the name exists); returns a write-only fd. Born with exactly `mode` (the umask is ignored)."""
        return _open_exact(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode, dir_fd)

    def chmod_at(self, dir_fd: int, name: str, mode: int) -> None:
        os.chmod(name, mode, dir_fd=dir_fd)

    def fchmod(self, fd: int, mode: int) -> None:
        os.fchmod(fd, mode)

    def utime_at(self, dir_fd: int, name: str, mtime_ns: int) -> None:
        """Set the modification time of the object itself (a symlink is not followed); the access time is kept."""
        atime_ns = os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_atime_ns
        os.utime(name, ns=(atime_ns, mtime_ns), dir_fd=dir_fd, follow_symlinks=False)

    def utime_fd(self, fd: int, mtime_ns: int) -> None:
        os.utime(fd, ns=(os.fstat(fd).st_atime_ns, mtime_ns))

    def unlink_at(self, dir_fd: int, name: str) -> None:
        os.unlink(name, dir_fd=dir_fd)

    def rmdir_at(self, dir_fd: int, name: str) -> None:
        os.rmdir(name, dir_fd=dir_fd)

    @property
    def rename_mode(self) -> str:
        """"atomic" when renameat2(RENAME_NOREPLACE) works here, else "locked" (check, then rename; not atomic against outside writers)."""
        from . import platform as _platform  # local import: platform imports errors only, but keep ioops light

        return _platform.probe().rename_mode

    def rename_noreplace(self, old_dir_fd: int, old: str, new_dir_fd: int, new: str) -> None:
        """Rename that never overwrites: FileExistsError when `new` exists."""
        from . import platform as _platform

        if self.rename_mode == "atomic":
            try:
                _platform.renameat2(old_dir_fd, old, new_dir_fd, new, _platform.RENAME_NOREPLACE)
            except OSError as exc:
                if exc.errno == errno.EEXIST:
                    raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), new) from None
                raise
            return
        try:  # "locked" mode: not atomic against another process creating `new` between the check and the rename
            os.stat(new, dir_fd=new_dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            os.rename(old, new, src_dir_fd=old_dir_fd, dst_dir_fd=new_dir_fd)
            return
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), new)

    def copy_file_at(self, src_dir_fd: int, src_name: str, dst_dir_fd: int, dst_name: str, *,
                     final_mode: int | None = None) -> tuple[str, int, os.stat_result]:
        """Copy a regular file into a NEW name, keeping its modification time and (unless `final_mode`) its mode.
        The copy is fsynced. Returns (sha256 hex of what was copied, size, stat of the source)."""
        src = os.stat(src_name, dir_fd=src_dir_fd, follow_symlinks=False)
        if not stat.S_ISREG(src.st_mode):
            raise OSError(errno.EINVAL, "not a regular file", src_name)
        fd_in = self.open_read_at(src_dir_fd, src_name)
        try:
            fd_out = self.create_at(dst_dir_fd, dst_name, _FILE_MODE)
            try:
                digest, size = hashlib.sha256(), 0
                while True:
                    block = self.read_chunk(fd_in)
                    if not block:
                        break
                    digest.update(block)
                    size += len(block)
                    self.append(fd_out, block)
                self.fchmod(fd_out, stat.S_IMODE(src.st_mode) if final_mode is None else final_mode)
                self.utime_fd(fd_out, src.st_mtime_ns)
                self.fsync(fd_out)
            finally:
                os.close(fd_out)
        finally:
            os.close(fd_in)
        return digest.hexdigest(), size, src

    def remove_tree_at(self, dir_fd: int, name: str) -> None:
        """Remove a file, symlink or whole folder tree, children first. Never follows a symlink."""
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if not stat.S_ISDIR(st.st_mode):
            self.unlink_at(dir_fd, name)
            return
        if stat.S_IMODE(st.st_mode) & 0o700 != 0o700:
            self.chmod_at(dir_fd, name, 0o700)  # we own what we remove; a folder we restricted must be openable again
        child = self.open_dir_at(dir_fd, name)
        try:
            for entry in self.listdir(child):
                self.remove_tree_at(child, entry)
        finally:
            os.close(child)
        self.rmdir_at(dir_fd, name)

    # --- atomic replace (the anchor) ---------------------------------------------------------------------------------
    def write_atomic(self, path: str, data: bytes) -> None:
        """Replace `path` with `data` so that a crash leaves the old content or the new, never a mixture."""
        tmp = path + ".tmp"
        fd = self.open_trunc(tmp)
        try:
            self.fchmod(fd, _FILE_MODE)
            self.append(fd, data)
            self.fsync(fd)
        finally:
            os.close(fd)
        self.rename_path(tmp, path)
        self.fsync_dir(os.path.dirname(path) or ".")

    def open_trunc(self, path: str) -> int:
        """Create or truncate `path` for writing (never through a symlink). A leftover read-only file of ours is replaced."""
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            return _open_exact(path, flags, _FILE_MODE)
        except PermissionError:   # a stale temporary file from an interrupted write, created read-only under a restrictive umask
            os.chmod(path, _FILE_MODE)
            return _open_exact(path, flags, _FILE_MODE)

    def rename_path(self, old: str, new: str) -> None:
        os.rename(old, new)

"""CrashSimOps: a crash-injecting `Ops` for the disk-model tests (R24; T7 and T7b). Test support, kept beside ioops.

It runs the real operations on a real (temporary) disk and adds three things:
  * every mutating primitive of `Ops` is counted; `crash_at=k` raises `SimulatedCrash` BEFORE primitive number k executes, so
    "the process died here" is just an index into a deterministic sequence of disk operations;
  * `torn_bytes=n` makes the crashing primitive, when it is an `append`, write only its first n bytes first (a half-written
    record or file);
  * it tracks, per file, how many bytes were durable (fsynced) when the crash happened, so `damage(...)` can apply the disk
    model of R24 to what a real disk may lose: journal bytes written after the last fsync may be kept, dropped or cut mid-record;
    other files (vault copies, user files) written after their last fsync may be kept, truncated, or absent.
File-system changes (create, rename, unlink, mkdir) up to the crash point always persist, in order.

THIS IS A MODEL. Passing tests built on it say "against our disk model, not real hardware": real disks can reorder writes,
tear sectors, or lose directory entries in ways it does not model.
"""
from __future__ import annotations

import os

from .errors import Crash
from .ioops import Ops

MUTATING = (
    "open_append_locked", "append", "truncate", "fsync", "fsync_dir", "mkdir_path", "chmod_path", "open_trunc", "rename_path",
    "mkdir_at", "symlink_at", "create_at", "chmod_at", "fchmod", "utime_at", "utime_fd", "unlink_at", "rmdir_at", "rename_noreplace",
)
JOURNAL_VARIANTS = ("keep", "drop", "cut")      # journal bytes written since the last fsync
DATA_VARIANTS = ("keep", "truncate", "absent")  # any other file written since its last fsync


class SimulatedCrash(Crash):
    """The modelled process died here. Not caught by the engine (it only handles OSError, Rejected and Conflict)."""


class CrashSimOps(Ops):
    def __init__(self, crash_at: int | None = None, torn_bytes: int | None = None) -> None:
        self.crash_at, self.torn_bytes = crash_at, torn_bytes
        self.armed = False
        self.count = 0
        self.trace: list[str] = []
        self.crashed = False
        self.synced: dict[str, int] = {}     # path -> bytes known durable
        self.written: set[str] = set()       # files this run wrote to or created

    # --- control ---------------------------------------------------------------------------------------------------
    def arm(self) -> None:
        self.armed, self.count, self.trace = True, 0, []

    def disarm(self) -> None:
        self.armed = False

    def _before(self, name: str) -> None:
        if not self.armed:
            return
        index = self.count
        self.count += 1
        self.trace.append(name)
        if self.crash_at is not None and index == self.crash_at:
            self.crashed = True
            raise SimulatedCrash(f"modelled crash before disk operation {index} ({name})")

    @staticmethod
    def _path_of(fd: int) -> str | None:
        try:
            return os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            return None

    def _note_new_file(self, fd: int, *, durable_size: int) -> None:
        path = self._path_of(fd)
        if path and self.armed:
            self.written.add(path)
            self.synced.setdefault(path, durable_size)

    # --- counted primitives ------------------------------------------------------------------------------------------
    def open_append_locked(self, path: str) -> int:
        self._before("open_append_locked")
        existed = os.path.exists(path)
        fd = super().open_append_locked(path)
        self._note_new_file(fd, durable_size=os.fstat(fd).st_size if existed else 0)
        return fd

    def append(self, fd: int, data: bytes) -> None:
        if self.armed and self.crash_at == self.count and self.torn_bytes is not None:
            cut = max(0, min(self.torn_bytes, len(data) - 1))
            self._note_new_file(fd, durable_size=os.fstat(fd).st_size)
            os.write(fd, data[:cut])                       # half of the record reaches the file...
            self.count += 1
            self.trace.append("append(torn)")
            self.crashed = True
            raise SimulatedCrash(f"modelled crash in the middle of an append ({cut} of {len(data)} bytes written)")
        self._before("append")
        if self.armed:
            self._note_new_file(fd, durable_size=os.fstat(fd).st_size)
        super().append(fd, data)

    def fsync(self, fd: int) -> None:
        self._before("fsync")
        super().fsync(fd)
        path = self._path_of(fd)
        if path and self.armed:
            self.synced[path] = os.fstat(fd).st_size

    def create_at(self, dir_fd: int, name: str, mode: int = 0o600) -> int:
        self._before("create_at")
        fd = super().create_at(dir_fd, name, mode)
        self._note_new_file(fd, durable_size=0)
        return fd

    def open_trunc(self, path: str) -> int:
        self._before("open_trunc")
        fd = super().open_trunc(path)
        self._note_new_file(fd, durable_size=0)
        return fd


def _follow_rename(ops: "CrashSimOps", old: str, new: str) -> None:
    """A renamed file or folder keeps its unsynced bytes: move the tracking entries to the new names."""
    prefix = old.rstrip("/") + "/"
    for table in (ops.synced,):
        for path in [p for p in table if p == old or p.startswith(prefix)]:
            table[new + path[len(old):]] = table.pop(path)
    for path in [p for p in ops.written if p == old or p.startswith(prefix)]:
        ops.written.discard(path)
        ops.written.add(new + path[len(old):])


def _fd_dir(fd: int) -> str | None:
    try:
        return os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        return None


def _rename_path(self: "CrashSimOps", old: str, new: str) -> None:
    self._before("rename_path")
    Ops.rename_path(self, old, new)
    if self.armed:
        _follow_rename(self, os.path.abspath(old), os.path.abspath(new))


def _rename_noreplace(self: "CrashSimOps", old_dir_fd: int, old: str, new_dir_fd: int, new: str) -> None:
    self._before("rename_noreplace")
    old_dir, new_dir = _fd_dir(old_dir_fd), _fd_dir(new_dir_fd)
    Ops.rename_noreplace(self, old_dir_fd, old, new_dir_fd, new)
    if self.armed and old_dir and new_dir:
        _follow_rename(self, os.path.join(old_dir, old), os.path.join(new_dir, new))


def _counted(name: str):
    original = getattr(Ops, name)

    def wrapper(self, *args, **kwargs):
        self._before(name)
        return original(self, *args, **kwargs)

    wrapper.__name__, wrapper.__doc__ = name, original.__doc__
    return wrapper


CrashSimOps.rename_path = _rename_path
CrashSimOps.rename_noreplace = _rename_noreplace
for _name in MUTATING:
    if _name not in CrashSimOps.__dict__:
        setattr(CrashSimOps, _name, _counted(_name))


# --- the disk model: what unsynced bytes may become -------------------------------------------------------------------------

def unsynced(ops: CrashSimOps) -> dict[str, tuple[int, int]]:
    """Files whose content is not fully durable: path -> (durable bytes, bytes on disk now)."""
    out = {}
    for path in ops.written:
        try:
            size = os.stat(path, follow_symlinks=False).st_size
        except OSError:
            continue
        durable = ops.synced.get(path, 0)
        if size > durable or (durable == 0 and path not in ops.synced):
            out[path] = (durable, size)
    return out


def applicable_variants(ops: CrashSimOps) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Which journal variants and which data variants make a difference for this crash (the rest would be the same disk)."""
    pending = unsynced(ops)
    journal = any(p.endswith("journal.jsonl") and size > durable for p, (durable, size) in pending.items())
    data = any(not p.endswith("journal.jsonl") and size > durable for p, (durable, size) in pending.items())
    return (JOURNAL_VARIANTS if journal else ("keep",), DATA_VARIANTS if data else ("keep",))


def damage(ops: CrashSimOps, journal: str = "keep", data: str = "keep") -> list[str]:
    """Apply the disk model to the files left by the crash. Returns what was done (for failure messages)."""
    done = []
    for path, (durable, size) in sorted(unsynced(ops).items()):
        extra = size - durable
        if extra <= 0:
            continue
        is_journal = path.endswith("journal.jsonl")
        variant = journal if is_journal else data
        if variant == "keep":
            continue
        if variant == "drop" or variant == "truncate":
            keep_bytes = durable if variant == "drop" else durable + extra // 2
        elif variant == "cut":
            keep_bytes = durable + extra // 2
        elif variant == "absent":
            if durable == 0:
                os.remove(path)
                done.append(f"removed {os.path.basename(path)}")
                continue
            keep_bytes = durable
        else:  # pragma: no cover
            raise ValueError(variant)
        os.truncate(path, keep_bytes)
        done.append(f"{variant}: {os.path.basename(path)} {size} -> {keep_bytes} bytes")
    return done

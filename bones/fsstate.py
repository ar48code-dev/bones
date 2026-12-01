"""Snapshots of a scope's tree at equivalence levels E1, E2, E3, and path resolution on a snapshot (R3, R7).

E1  structure + content: which paths exist, their kinds, file content (SHA-256), symlink targets.
E2  E1 + permission bits (files and folders; a symlink's own mode is ignored, Linux does not use it).
E3  E2 + modification times (nanoseconds) of files, folders and symlinks.
Each level includes the one below. `achieved_level` reports the highest level two snapshots agree on.

`take(scope)` reads a real tree through the scope's directory fd: it never follows symlinks, never writes, and refuses
special files (fifo, socket, device) with a named rule instead of guessing. `Snapshot.resolve` applies the same
path rules as `Scope.resolve` to a snapshot, so the simulator can decide without touching the disk. The lexical
front end (`scope._parse`: absolute, empty, NUL, name and path length, trailing slash) is SHARED with Scope; the walk
itself (`..`, symlink splicing, missing components, permissions) is a separate implementation, checked against Scope on
random trees in tests/properties/test_p2_*: the earlier prototype's simulator and executor rejected paths by different
rules and nobody noticed. A bug in `_parse` would affect both and is covered by tests/unit/test_scope_*. Predicted snapshots (from the simulator) carry `mtime_ns=None` ("not
predicted"); comparing them at E3 raises ValueError.

Limits: a snapshot is a picture of one instant; other processes can change the tree while `take` runs (detected only
for the cases noted in the code). Hard links, extended attributes, ACLs and ownership are not captured (CONTRACT
section 10). Content is hashed in full ("deep"); the cheaper `stat` mode belongs to the manifest task (T20).
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from collections import deque
from dataclasses import dataclass, replace
from typing import Iterable, Iterator, Mapping

from .errors import Conflict, Rejected
from .scope import MAX_SYMLINK_HOPS, Scope, ScopedPath, _parse

Parts = tuple[str, ...]
LEVELS = ("E1", "E2", "E3")
MAX_ENTRIES = 100_000
MAX_DEPTH = 200
NAME_MAX = 255  # bytes, Linux
_CHUNK = 1 << 20


@dataclass(frozen=True)
class Entry:
    kind: str                      # "file", "dir" or "symlink"
    mode: int | None = None        # permission bits (stat.S_IMODE); None for symlinks
    size: int | None = None        # files only
    mtime_ns: int | None = None    # None = not predicted (simulator output)
    digest: str | None = None      # files: SHA-256 hex of the content
    target: str | None = None      # symlinks: the link text, exactly as stored


def rel_of(parts: Parts) -> str:
    return "/".join(parts) if parts else "."


@dataclass(frozen=True)
class Snapshot:
    entries: Mapping[Parts, Entry]  # () is the scope root; treat as immutable

    def __len__(self) -> int:
        return len(self.entries)

    def get(self, parts: Parts) -> Entry | None:
        return self.entries.get(parts)

    def children(self, parts: Parts) -> Iterator[Parts]:
        n = len(parts)
        return (p for p in self.entries if len(p) == n + 1 and p[:n] == parts)

    def subtree(self, parts: Parts) -> list[Parts]:
        """`parts` itself and everything below it (component-wise, never a string prefix)."""
        n = len(parts)
        return [p for p in self.entries if p[:n] == parts]

    # --- comparison ---------------------------------------------------------------------------------------------
    def diff(self, other: "Snapshot", level: str = "E3", limit: int = 20) -> list[str]:
        """Human-readable differences at `level` (empty list = equivalent at that level)."""
        if level not in LEVELS:
            raise ValueError(f"level must be one of {LEVELS}")
        out: list[str] = []
        for parts in sorted(set(self.entries) | set(other.entries)):
            a, b = self.entries.get(parts), other.entries.get(parts)
            if a is None or b is None:
                out.append(f"{rel_of(parts)}: {'missing' if a is None else 'present'} in first, "
                           f"{'missing' if b is None else 'present'} in second")
            else:
                for field in _fields_at(level):
                    if field == "mtime_ns" and (a.mtime_ns is None or b.mtime_ns is None):
                        raise ValueError("E3 needs modification times; a predicted snapshot does not have them")
                    if getattr(a, field) != getattr(b, field):
                        out.append(f"{rel_of(parts)}: {field} {getattr(a, field)!r} != {getattr(b, field)!r}")
            if len(out) >= limit:
                out.append("... (more differences not listed)")
                break
        return out

    def equivalent(self, other: "Snapshot", level: str = "E3") -> bool:
        return not self.diff(other, level, limit=1)

    def achieved_level(self, other: "Snapshot") -> str | None:
        """Highest of E3, E2, E1 at which the two agree, or None. Needs real mtimes on both sides for E3."""
        best = None
        for level in LEVELS:
            if level == "E3" and any(e.mtime_ns is None for e in (*self.entries.values(), *other.entries.values())):
                break
            if self.equivalent(other, level):
                best = level
            else:
                break
        return best

    def signature(self, parts: Parts) -> str | None:
        """E2 signature of the object at `parts` and everything below it, or None if it does not exist."""
        if parts not in self.entries:
            return None
        n = len(parts)
        return signature({p[n:]: e for p, e in self.entries.items() if p[:n] == parts})

    # --- derived snapshots (used by the simulator) --------------------------------------------------------------
    def without_mtimes(self) -> "Snapshot":
        return Snapshot({p: replace(e, mtime_ns=None) for p, e in self.entries.items()})

    # --- path resolution on the snapshot ------------------------------------------------------------------------
    def resolve(self, rel: str, enforce_permissions: bool = True) -> ScopedPath:
        """The same rules as Scope.resolve, decided from this snapshot alone (no disk access).
        With `enforce_permissions` it also refuses to look inside a folder whose owner execute bit is off, as the
        kernel does for an ordinary user (root bypasses permission bits, so pass False when running as root)."""
        components, follow_final = _parse(rel)
        phys: list[str] = []
        missing: list[str] = []
        queue = deque((c, False) for c in components)  # (component, came_from_a_symlink_target)
        hops = 0
        while queue:
            name, from_link = queue.popleft()
            if missing:  # below something that does not exist: purely lexical
                if name == "..":
                    missing.pop()
                else:
                    missing.append(name)
                continue
            here = self.entries[tuple(phys)]
            if enforce_permissions and here.mode is not None and not here.mode & 0o100:
                raise Rejected("R2.permission_denied", "a folder on the path cannot be searched")
            if name == "..":
                if not phys:
                    raise Rejected("R2.escapes_scope", "'..' would climb above the scope root")
                phys.pop()
                continue
            child = self.entries.get((*phys, name))
            if child is None:
                if from_link:
                    raise Rejected("R2.dangling_symlink", "a symlink points at something that does not exist")
                missing.append(name)
                continue
            is_last = not queue
            if child.kind == "symlink":
                if is_last and not follow_final:
                    phys.append(name)  # named, not followed
                    continue
                hops += 1
                if hops > MAX_SYMLINK_HOPS:
                    raise Rejected("R2.symlink_loop", f"more than {MAX_SYMLINK_HOPS} symbolic links")
                target = child.target or ""
                if target.startswith("/"):
                    raise Rejected("R2.absolute_symlink", "a symlink with an absolute target cannot be traversed")
                for part in reversed([c for c in target.split("/") if c not in ("", ".")]):
                    queue.appendleft((part, True))
                continue
            if queue and child.kind != "dir":
                raise Rejected("R2.not_a_directory", f"{name!r} is not a directory")
            phys.append(name)
        final = self.entries[tuple(phys)]
        if follow_final and not missing and final.kind != "dir":
            raise Rejected("R2.not_a_directory", "the path ends with '/' but names something that is not a directory")
        parts = (*phys, *missing)
        return ScopedPath(rel=rel_of(parts), parts=parts, exists=not missing, identity=None)


def _fields_at(level: str) -> Iterable[str]:
    fields = ["kind", "digest", "target"]
    if level in ("E2", "E3"):
        fields.append("mode")
    if level == "E3":
        fields.append("mtime_ns")
    return fields


def _hash_file(dir_fd: int, name: str, expected: os.stat_result) -> str:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        now = os.fstat(fd)
        if (now.st_dev, now.st_ino) != (expected.st_dev, expected.st_ino) or not stat.S_ISREG(now.st_mode):
            raise Conflict("a file was replaced while it was being read", path=name)
        digest = hashlib.sha256()
        while True:
            block = os.read(fd, _CHUNK)
            if not block:
                break
            digest.update(block)
        return digest.hexdigest()
    finally:
        os.close(fd)


def _entry_of(dir_fd: int, name: str, st: os.stat_result) -> Entry:
    if stat.S_ISREG(st.st_mode):
        return Entry("file", mode=stat.S_IMODE(st.st_mode), size=st.st_size, mtime_ns=st.st_mtime_ns, digest=_hash_file(dir_fd, name, st))
    if stat.S_ISLNK(st.st_mode):
        return Entry("symlink", mtime_ns=st.st_mtime_ns, target=os.readlink(name, dir_fd=dir_fd))
    return Entry("dir", mode=stat.S_IMODE(st.st_mode), mtime_ns=st.st_mtime_ns)


def read_object(dir_fd: int, name: str, parts: Parts, entries: dict[Parts, Entry], *, max_entries: int = MAX_ENTRIES) -> None:
    """Read the object `name` inside folder `dir_fd` (and everything below it) into `entries`, keyed from `parts`.
    Never follows a symlink. Raises Rejected: R3.unreadable (permission or a vanished file), R3.unsupported_object,
    R3.too_deep, R3.too_large."""
    if len(parts) > MAX_DEPTH:
        raise Rejected("R3.too_deep", f"folders nested more than {MAX_DEPTH} levels")
    if len(entries) >= max_entries:
        raise Rejected("R3.too_large", f"more than {max_entries} entries in the scope")
    label = "/".join(parts) or name
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode) or stat.S_ISDIR(st.st_mode)):
            raise Rejected("R3.unsupported_object", f"{label!r} is a special file (fifo, socket or device)")
        entries[parts] = _entry_of(dir_fd, name, st)
        if stat.S_ISDIR(st.st_mode):
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
            try:
                with os.scandir(child) as it:
                    names = sorted(e.name for e in it)
                for sub in names:
                    read_object(child, sub, (*parts, sub), entries, max_entries=max_entries)
            finally:
                os.close(child)
    except (PermissionError, FileNotFoundError, NotADirectoryError) as exc:
        raise Rejected("R3.unreadable", f"{label!r} cannot be read ({exc.strerror})") from None
    except Conflict:
        raise Rejected("R3.unreadable", f"{label!r} changed while it was being read") from None


def read_at(dir_fd: int, name: str) -> dict[Parts, Entry] | None:
    """The object `name` in `dir_fd` as entries relative to itself (key () is the object), or None if it does not exist."""
    entries: dict[Parts, Entry] = {}
    try:
        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    read_object(dir_fd, name, (), entries)
    return entries


def signature(entries: Mapping[Parts, Entry]) -> str:
    """E2 signature of a tree of entries (relative keys): kind, mode, content digest or link text, structure. Never mtimes."""
    rows = [[list(p), e.kind, e.mode, e.digest, e.target] for p, e in sorted(entries.items())]
    text = json.dumps(rows, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(b"bones-sig-v1\n" + text.encode("ascii")).hexdigest()


def take(scope: Scope, *, max_entries: int = MAX_ENTRIES) -> Snapshot:
    """Read the whole tree under the scope root (deep: every file is hashed). Writes nothing, follows no symlink."""
    entries: dict[Parts, Entry] = {}
    root = os.fstat(scope.root_fd)
    entries[()] = Entry("dir", mode=stat.S_IMODE(root.st_mode), mtime_ns=root.st_mtime_ns)
    try:
        with os.scandir(scope.root_fd) as it:
            names = sorted(e.name for e in it)
    except PermissionError:
        raise Rejected("R3.unreadable", "the scope root cannot be listed") from None
    for name in names:
        read_object(scope.root_fd, name, (name,), entries, max_entries=max_entries)
    return Snapshot(entries)


def snapshot_to_bytes(snapshot: Snapshot) -> bytes:
    """Canonical JSON (ASCII, sorted) of a snapshot, for the pre-plan snapshot file."""
    rows = [[list(p), e.kind, e.mode, e.size, e.mtime_ns, e.digest, e.target] for p, e in sorted(snapshot.entries.items())]
    return json.dumps({"v": 1, "entries": rows}, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def snapshot_from_bytes(raw: bytes) -> Snapshot:
    obj = json.loads(raw.decode("ascii"))
    if obj.get("v") != 1:
        raise ValueError("unsupported snapshot version")
    return Snapshot({tuple(p): Entry(kind, mode, size, mtime, digest, target) for p, kind, mode, size, mtime, digest, target in obj["entries"]})

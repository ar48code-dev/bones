"""Canonical manifest and the single SHA-256 state root of a scope (R23, T20).

A manifest lists every entry of the scope, sorted by raw path bytes. For each entry: path, kind, size, permission bits,
modification time in nanoseconds, and the symlink text or the content hash. The STATE ROOT is one SHA-256 over that list. A token
that approves a plan is bound to the state root, so approving a plan for one state of the folder cannot be replayed on another.
There is no Merkle tree: one flat hash, as the requirement says.

Two modes. The mode is part of the hashed bytes, so a `stat` root and a `deep` root never compare equal.
  deep  every file is read and hashed. The default for the hosted sandbox, the fuzz harness and the tests.
  stat  the whole scope is described from stat() alone; only the objects a plan touches (and everything beneath a touched folder)
        get a content hash, cached by (device, inode, size, mtime_ns).
THE LIMIT, stated wherever the numbers are: in `stat` mode a file the plan does not touch that is edited WITHOUT changing its size or
its modification time is not detected, and neither is a touched file served from the cache whose size and time did not change.
`deep` is the mode to trust; `stat` is the cheap mode for big folders.

Encoding. Fields are length-prefixed (`<byte length>:<bytes>`), never separated by a character, so a name or link text containing
newlines, colons or digits can never make two different trees produce the same bytes. Directories and symlinks carry NO size:
a directory's st_size changes with its history (it can stay large after entries are removed), which would make a restored folder
look different.

Caps (R23): 100,000 entries and 512 MiB hashed per plan. Above a cap the plan is rejected with the reason, before any hashing starts.
Entries are read through the scope's directory descriptor, never by path string, and symlinks are never followed.
Standard library only."""
from __future__ import annotations

import hashlib
import os
import stat
from collections import OrderedDict
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .actions import Action, Plan
from .errors import Rejected
from .fsstate import MAX_DEPTH, Parts, Snapshot, rel_of
from .scope import Scope

MODES = ("deep", "stat")
DOMAIN = b"bones-manifest-v1\n"
_CHUNK = 1 << 20
MAX_ENTRIES = 100_000
MAX_HASH_BYTES = 512 * 1024 * 1024


@dataclass(frozen=True)
class Limits:
    max_entries: int = MAX_ENTRIES
    max_hash_bytes: int = MAX_HASH_BYTES

    def __post_init__(self) -> None:
        for name in ("max_entries", "max_hash_bytes"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True)
class ManifestEntry:
    path: str                      # "." is the scope root
    kind: str                      # "file", "dir" or "symlink"
    size: Optional[int]            # files only
    mode: Optional[int]            # permission bits; None for symlinks
    mtime_ns: int
    detail: Optional[str]          # file: SHA-256 hex of the content, or None when not hashed (stat mode); symlink: the link text


@dataclass(frozen=True)
class Manifest:
    mode: str
    entries: Tuple[ManifestEntry, ...]


class HashCache:
    """Content hashes remembered by (device, inode, size, mtime_ns); bounded, least recently used goes first."""

    def __init__(self, max_items: int = 50_000) -> None:
        self._items: "OrderedDict[Tuple[int, int, int, int], str]" = OrderedDict()
        self._max = max_items

    def get(self, key: Tuple[int, int, int, int]) -> Optional[str]:
        value = self._items.get(key)
        if value is not None:
            self._items.move_to_end(key)
        return value

    def put(self, key: Tuple[int, int, int, int], value: str) -> None:
        self._items[key] = value
        self._items.move_to_end(key)
        while len(self._items) > self._max:
            self._items.popitem(last=False)

    def __len__(self) -> int:
        return len(self._items)


def _hash_file(dir_fd: int, name: str, expected: os.stat_result) -> str:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        now = os.fstat(fd)
        if (now.st_dev, now.st_ino) != (expected.st_dev, expected.st_ino) or not stat.S_ISREG(now.st_mode):
            raise Rejected("R3.unreadable", f"{name!r} was replaced while it was being read")
        digest = hashlib.sha256()
        while True:
            block = os.read(fd, _CHUNK)
            if not block:
                break
            digest.update(block)
        return digest.hexdigest()
    finally:
        os.close(fd)


def _covered(parts: Parts, touched: Set[Parts]) -> bool:
    """True when `parts` is a touched path or lies beneath one."""
    return any(parts[: len(t)] == t for t in touched)


def build_manifest(scope: Scope, mode: str = "deep", *, touched: Iterable[Parts] = (), cache: Optional[HashCache] = None,
                   limits: Optional[Limits] = None) -> Manifest:
    """Describe the whole scope. Raises Rejected: R23.too_many_entries, R23.too_many_bytes, R3.unreadable, R3.unsupported_object, R3.too_deep."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    limits = limits or Limits()
    wanted: Set[Parts] = {tuple(t) for t in touched}
    rows: List[Tuple[Parts, os.stat_result, Optional[str]]] = []

    def walk(dir_fd: int, parts: Parts) -> None:
        try:
            with os.scandir(dir_fd) as it:
                names = sorted(e.name for e in it)
        except PermissionError:
            raise Rejected("R3.unreadable", f"{rel_of(parts)!r} cannot be listed") from None
        for name in names:
            here = (*parts, name)
            if len(here) > MAX_DEPTH:
                raise Rejected("R3.too_deep", f"folders nested more than {MAX_DEPTH} levels")
            if len(rows) + 1 >= limits.max_entries:                    # +1: the scope root is an entry of the manifest too
                raise Rejected("R23.too_many_entries", f"more than {limits.max_entries} entries in the scope")
            try:
                st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except (FileNotFoundError, PermissionError):
                raise Rejected("R3.unreadable", f"{rel_of(here)!r} cannot be read") from None
            if stat.S_ISLNK(st.st_mode):
                rows.append((here, st, os.readlink(name, dir_fd=dir_fd)))
            elif stat.S_ISREG(st.st_mode):
                rows.append((here, st, None))
            elif stat.S_ISDIR(st.st_mode):
                rows.append((here, st, None))
                try:
                    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
                except (PermissionError, FileNotFoundError, NotADirectoryError):
                    raise Rejected("R3.unreadable", f"{rel_of(here)!r} cannot be read") from None
                try:
                    walk(child, here)
                finally:
                    os.close(child)
            else:
                raise Rejected("R3.unsupported_object", f"{rel_of(here)!r} is a special file (fifo, socket or device)")

    root_st = os.fstat(scope.root_fd)
    walk(scope.root_fd, ())

    # decide what must be hashed, and refuse BEFORE reading a single byte when it is too much
    to_hash: List[int] = []
    pending_bytes = 0
    for i, (parts, st, _) in enumerate(rows):
        if not stat.S_ISREG(st.st_mode):
            continue
        if mode == "stat" and not _covered(parts, wanted):
            continue
        if mode == "stat" and cache is not None and cache.get((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)) is not None:
            continue
        to_hash.append(i)
        pending_bytes += st.st_size
    if pending_bytes > limits.max_hash_bytes:
        raise Rejected("R23.too_many_bytes", f"{pending_bytes} bytes would have to be hashed; the limit is {limits.max_hash_bytes}")

    digests: Dict[int, str] = {}
    for i in to_hash:
        parts, st, _ = rows[i]
        parent = _open_parent(scope, parts)
        try:
            digests[i] = _hash_file(parent, parts[-1], st)
        finally:
            os.close(parent)
        if cache is not None:
            cache.put((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns), digests[i])

    entries: List[ManifestEntry] = [ManifestEntry(".", "dir", None, stat.S_IMODE(root_st.st_mode), root_st.st_mtime_ns, None)]
    for i, (parts, st, link) in enumerate(rows):
        path = rel_of(parts)
        if stat.S_ISLNK(st.st_mode):
            entries.append(ManifestEntry(path, "symlink", None, None, st.st_mtime_ns, link))
        elif stat.S_ISDIR(st.st_mode):
            entries.append(ManifestEntry(path, "dir", None, stat.S_IMODE(st.st_mode), st.st_mtime_ns, None))
        else:
            digest = digests.get(i)
            if digest is None and cache is not None:
                digest = cache.get((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))
            entries.append(ManifestEntry(path, "file", st.st_size, stat.S_IMODE(st.st_mode), st.st_mtime_ns, digest))
    entries.sort(key=lambda e: os.fsencode(e.path))
    return Manifest(mode, tuple(entries))


def _open_parent(scope: Scope, parts: Parts) -> int:
    fd = os.dup(scope.root_fd)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


def manifest_from_snapshot(snapshot: Snapshot) -> Manifest:
    """The `deep` manifest of an `fsstate.Snapshot`: a second, independent route to the same description (used as the test oracle)."""
    entries = []
    for parts, e in snapshot.entries.items():
        path = rel_of(parts)
        if e.kind == "symlink":
            entries.append(ManifestEntry(path, "symlink", None, None, e.mtime_ns, e.target))
        elif e.kind == "dir":
            entries.append(ManifestEntry(path, "dir", None, e.mode, e.mtime_ns, None))
        else:
            entries.append(ManifestEntry(path, "file", e.size, e.mode, e.mtime_ns, e.digest))
    entries.sort(key=lambda e: os.fsencode(e.path))
    return Manifest("deep", tuple(entries))


def _field(value: object) -> bytes:
    data = b"-" if value is None else (os.fsencode(value) if isinstance(value, str) else str(value).encode("ascii"))
    return str(len(data)).encode("ascii") + b":" + data


def manifest_bytes(manifest: Manifest) -> bytes:
    """The canonical bytes that are hashed: domain tag, mode, then one record per entry with length-prefixed fields."""
    out = [DOMAIN, _field(manifest.mode), b"\n"]
    for e in manifest.entries:
        out.extend(_field(x) for x in (e.path, e.kind, e.size, e.mode, e.mtime_ns, e.detail))
        out.append(b"\n")
    return b"".join(out)


def state_root(manifest: Manifest) -> str:
    return hashlib.sha256(manifest_bytes(manifest)).hexdigest()


def touched_by(scope: Scope, plan: Plan) -> Set[Parts]:
    """Every path a plan names, resolved through the scope (so `./a//b` and a link into the tree name the real object)."""
    out: Set[Parts] = set()
    for action in plan.actions:
        for name in ("src", "dst", "path"):
            rel = getattr(action, name, None)
            if rel is not None:
                out.add(scope.resolve(rel).parts)
    return out

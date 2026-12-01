"""Scope enforcement (R2, R22): resolve a relative path beneath a root, or refuse with a named rule.

`Scope(root, mode)` opens the root ONCE as a directory fd (after `realpath` of the root only). Every path is then
resolved relative to that fd; no path string is ever re-resolved from "/", and no string-prefix comparison is used.

Rules (identical in both modes):
  * the path is relative, non-empty, has no NUL byte; names are literal (no Unicode normalisation, case folding or
    percent-decoding; backslash is an ordinary character);
  * `..` never climbs above the root at any point, even if the path later re-enters by the root's own name;
  * a symlink may be traversed only if its target is relative and stays beneath the root; absolute targets, targets
    that climb out, loops (more than 40 hops) and dangling links are rejected;
  * the final component is never followed (a symlink is named, not traversed) unless the path ends with "/" or "/.";
  * components that do not exist are allowed (destinations); only the existing prefix is checked; nothing is created.

Modes:
  "fdwalk"  baseline, always available: walk component by component with `openat(O_PATH|O_NOFOLLOW)` on directory
            fds, reading symlinks with `readlink` and splicing relative targets into the remaining path.
  "kernel"  `openat2(RESOLVE_BENEATH|RESOLVE_NO_MAGICLINKS)` finds the longest existing prefix. The canonical name of
            that prefix is read back from `/proc/self/fd` and split into components (component-wise comparison with
            the root's components; this names the result, the kernel made the decision).

`resolve` returns a `ScopedPath` whose `rel` is the canonical physical path: symlinks met in the middle are replaced
by what they point to, `..` is applied physically, and a final symlink keeps its own name. The `identity`
(st_dev, st_ino) is that of the deepest object that existed at the time of the check.

Limit: a ScopedPath is a verdict about one instant. Another process can change the tree afterwards; callers that act
on it must keep using fd-relative operations and re-check (the journal's conflict checks detect, not prevent, that).
"""
from __future__ import annotations

import errno
import os
import stat
from collections import deque
from dataclasses import dataclass
from typing import Sequence

from . import platform as _platform
from .errors import Rejected, UnsupportedPlatform
from .platform import kernel_mode_available

__all__ = ["Scope", "ScopedPath", "kernel_mode_available", "MAX_SYMLINK_HOPS"]

MAX_SYMLINK_HOPS = 40
PATH_MAX = 4096  # Linux
NAME_MAX = 255   # bytes in one component, Linux
MODES = ("fdwalk", "kernel")
_OPEN_PATH = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC


@dataclass(frozen=True)
class ScopedPath:
    rel: str                          # canonical relative path, "/" separated; "." is the scope root
    parts: tuple[str, ...]            # the same path as components (empty for the root)
    exists: bool                      # False when the last components do not exist yet (a destination)
    identity: tuple[int, int] | None  # (st_dev, st_ino) of the deepest existing object seen


def _parse(path: object) -> tuple[list[str], bool]:
    """Lexical checks shared by both modes. Returns (components without '' and '.', follow_final)."""
    if not isinstance(path, str):
        raise Rejected("R2.not_a_string", "a path must be a string")
    if path == "":
        raise Rejected("R2.empty_path", "an empty path is not a location")
    if "\x00" in path:
        raise Rejected("R2.nul_byte", "a path may not contain a NUL byte")
    if path.startswith("/"):
        raise Rejected("R2.absolute_path", "paths must be relative to the scope root")
    try:
        encoded = os.fsencode(path)
    except UnicodeEncodeError:
        raise Rejected("R2.bad_encoding", "the path cannot be encoded as a file name") from None
    if len(encoded) >= PATH_MAX:  # the kernel refuses these in kernel mode; make both modes say the same
        raise Rejected("R2.path_too_long", f"a path must be shorter than {PATH_MAX} bytes")
    raw = path.split("/")
    for part in raw:  # the kernel refuses an over-long name even after a component that does not exist; so do we
        if len(os.fsencode(part)) > NAME_MAX:
            raise Rejected("R2.name_too_long", f"a name is longer than {NAME_MAX} bytes")
    follow_final = path.endswith("/") or raw[-1] == "."
    return [c for c in raw if c not in ("", ".")], follow_final


def _rule_for_errno(code: int | None) -> tuple[str, str]:
    table = {
        errno.EXDEV: ("R2.escapes_scope", "the path leaves the scope"),
        errno.ELOOP: ("R2.symlink_loop", "too many symbolic links"),
        errno.ENOTDIR: ("R2.not_a_directory", "a component that is not a directory was traversed"),
        errno.ENAMETOOLONG: ("R2.name_too_long", "a name is too long"),
        errno.EACCES: ("R2.permission_denied", "permission denied while resolving"),
        errno.EPERM: ("R2.permission_denied", "permission denied while resolving"),
    }
    return table.get(code, ("R2.unresolvable", f"the path could not be resolved (errno {code})"))  # type: ignore[arg-type]


def _fd_components(fd: int) -> list[str]:
    target = os.readlink(f"/proc/self/fd/{fd}")
    if not target.startswith("/"):
        raise Rejected("R2.unresolvable", "the resolved object has no path")
    return [c for c in target.split("/") if c]


def _result(parts: Sequence[str], exists: bool, identity: tuple[int, int] | None) -> ScopedPath:
    return ScopedPath(rel="/".join(parts) if parts else ".", parts=tuple(parts), exists=exists, identity=identity)


class Scope:
    def __init__(self, root: "str | os.PathLike[str]", mode: str = "fdwalk") -> None:
        _platform.require_supported()
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}, not {mode!r}")
        if mode == "kernel" and not kernel_mode_available():
            raise UnsupportedPlatform("kernel scope mode needs openat2 with RESOLVE_BENEATH, which is not available here")
        self.mode = mode
        self.root_path = os.path.realpath(os.fspath(root))  # for messages and the state-directory check only; never used to resolve
        self._root_fd = os.open(self.root_path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        self._closed = False

    # --- lifecycle ---------------------------------------------------------------------------------------------
    def close(self) -> None:
        if not self._closed:
            self._closed = True
            os.close(self._root_fd)

    def __enter__(self) -> "Scope":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __del__(self) -> None:  # pragma: no cover - best effort
        try:
            self.close()
        except Exception:
            pass

    @property
    def root_fd(self) -> int:
        """The directory fd every operation is relative to. Owned by the Scope; do not close it."""
        if self._closed:
            raise ValueError("scope is closed")
        return self._root_fd

    def modes(self) -> dict[str, str]:
        """What the journal records (R22): the scope mode in force and the rename mode available on this host."""
        return {"scope_mode": self.mode, "rename_mode": _platform.probe().rename_mode}

    # --- resolution --------------------------------------------------------------------------------------------
    def resolve(self, rel: str) -> ScopedPath:
        """Return the canonical location of `rel` beneath the root, or raise Rejected naming the rule.
        Never creates, changes or follows-out anything."""
        components, follow_final = _parse(rel)
        root_fd = self.root_fd
        try:
            if self.mode == "kernel":
                return self._resolve_kernel(root_fd, components, follow_final)
            return self._resolve_fdwalk(root_fd, components, follow_final)
        except OSError as exc:
            rule, message = _rule_for_errno(exc.errno)
            raise Rejected(rule, message) from None

    def _resolve_fdwalk(self, root_fd: int, components: list[str], follow_final: bool) -> ScopedPath:
        dir_fds = [root_fd]  # dir_fds[0] is the root (not ours to close); dir_fds[i] is the object named names[i-1]
        names: list[str] = []
        missing: list[str] = []
        queue = deque((name, False) for name in components)  # (component, came_from_a_symlink_target)
        hops = 0
        try:
            while queue:
                name, from_link = queue.popleft()
                if missing:  # below a component that does not exist: purely lexical
                    if name == "..":
                        missing.pop()
                    else:
                        missing.append(name)
                    continue
                if name == "..":
                    if not os.access(".", os.X_OK, dir_fd=dir_fds[-1]):  # the kernel needs search permission for ".." too
                        raise Rejected("R2.permission_denied", "a folder on the path cannot be searched")
                    if not names:
                        raise Rejected("R2.escapes_scope", "'..' would climb above the scope root")
                    os.close(dir_fds.pop())
                    names.pop()
                    continue
                try:
                    fd = os.open(name, _OPEN_PATH, dir_fd=dir_fds[-1])
                except FileNotFoundError:
                    if from_link:
                        raise Rejected("R2.dangling_symlink", "a symlink points at something that does not exist") from None
                    missing.append(name)
                    continue
                mode = os.fstat(fd).st_mode
                is_last = not queue
                if stat.S_ISLNK(mode):
                    if is_last and not follow_final:
                        dir_fds.append(fd)  # named, not followed
                        names.append(name)
                        continue
                    try:
                        target = os.readlink("", dir_fd=fd)  # the link we opened, not whatever the name means now
                    finally:
                        os.close(fd)
                    hops += 1
                    if hops > MAX_SYMLINK_HOPS:
                        raise Rejected("R2.symlink_loop", f"more than {MAX_SYMLINK_HOPS} symbolic links")
                    if target.startswith("/"):
                        raise Rejected("R2.absolute_symlink", "a symlink with an absolute target cannot be traversed")
                    for part in reversed([c for c in target.split("/") if c not in ("", ".")]):
                        queue.appendleft((part, True))
                    continue
                if queue and not stat.S_ISDIR(mode):
                    os.close(fd)
                    raise Rejected("R2.not_a_directory", f"{name!r} is not a directory")
                dir_fds.append(fd)
                names.append(name)
            last = os.fstat(dir_fds[-1])
            if follow_final and not missing and not stat.S_ISDIR(last.st_mode):
                raise Rejected("R2.not_a_directory", "the path ends with '/' but names something that is not a directory")
            return _result([*names, *missing], not missing, (last.st_dev, last.st_ino))
        finally:
            for fd in dir_fds[1:]:
                os.close(fd)

    def _resolve_kernel(self, root_fd: int, components: list[str], follow_final: bool) -> ScopedPath:
        comps = list(components)
        while True:
            n = len(comps)
            fd = -1
            k = n
            while k >= 0:
                if k == 0:
                    fd = os.dup(root_fd)
                    break
                follow = follow_final if k == n else True  # a prefix that is not the whole path is traversed
                path = "/".join(comps[:k]) + ("/" if follow else "")
                try:
                    fd = _platform.openat2(root_fd, path, _OPEN_PATH, _platform.RESOLVE_BENEATH | _platform.RESOLVE_NO_MAGICLINKS)
                    break
                except FileNotFoundError:
                    k -= 1
            try:
                st = os.fstat(fd)
                identity = (st.st_dev, st.st_ino)
                root_parts = _fd_components(root_fd)
                here = _fd_components(fd)
                if here[:len(root_parts)] != root_parts:  # component-wise; the kernel already decided containment
                    raise Rejected("R2.scope_changed", "the scope root moved while resolving")
                existing = here[len(root_parts):]
                if k == n:
                    return _result(existing, True, identity)
                first = comps[k]
                if first == "..":
                    raise Rejected("R2.unresolvable", "the path could not be resolved")
                try:
                    os.stat(first, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:  # it exists, so the lookup failed only because it is a symlink to something missing
                    raise Rejected("R2.dangling_symlink", "a symlink points at something that does not exist")
                absent: list[str] = []  # names below the first missing one are lexical, as in fdwalk
                restart = None
                for j, name in enumerate(comps[k:]):
                    if name == "..":
                        absent.pop()
                        if not absent:  # back at the existing directory: the rest is physical again
                            restart = j
                            break
                    else:
                        absent.append(name)
                if restart is None:
                    return _result([*existing, *absent], False, identity)
            finally:
                os.close(fd)
            tail = comps[k + restart + 1:]
            comps = comps[:k] + tail
            if not tail:
                follow_final = True  # "x/new/.." names the directory x (traversed), not a link called x

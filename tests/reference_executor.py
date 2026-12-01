"""A minimal REFERENCE EXECUTOR, kept only as a CROSS-CHECK for Property P2. It is NOT the engine.
P2 now also runs against the real engine (tests/properties/test_engine_properties.py, P2c); this independent executor stays so
that simulator rejections are still confirmed by something that is not the simulator.

It exists so the simulator can be compared with real disk effects before the engine exists. To keep the comparison
independent of the simulator's model of the kernel, it lets the kernel decide wherever it can:
  * paths are resolved with `bones.scope.Scope.resolve` (the real, separately tested resolver);
  * rename uses renameat2(RENAME_NOREPLACE) on directory fds (the kernel decides: exists, into itself, permissions);
  * mkdir, file creation, open-for-read and chmod are plain syscalls; any OSError is a rejection;
  * "trash" reads everything it would copy into a vault (kernel read and search checks), asks the kernel with
    access(2) whether every folder that loses entries is writable, and only then removes. A failure after removal
    started raises AssertionError: it means the pre-check missed a case, which is what P2 is looking for.
A step either completes or changes nothing. It does not model a vault, a journal or undo.
"""
from __future__ import annotations

import os
import stat

from bones import platform as bp
from bones.actions import Action, Chmod, Copy, Mkdir, Move, Trash
from bones.errors import Rejected
from bones.scope import Scope

_PATH_DIR = os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC


class StepRejected(Exception):
    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


def _parent_fd(scope: Scope, parts: tuple[str, ...]) -> int:
    """An O_PATH fd on the parent folder of a canonical location (no symlinks inside `parts`)."""
    path = "/".join(parts[:-1]) or "."
    try:
        return os.open(path, _PATH_DIR, dir_fd=scope.root_fd)
    except OSError as exc:
        raise StepRejected(f"cannot reach the parent folder: {exc.strerror}") from None


def _lstat(parent_fd: int, name: str) -> os.stat_result:
    try:
        return os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except OSError as exc:
        raise StepRejected(f"cannot look at {name!r}: {exc.strerror}") from None


def execute_step(scope: Scope, action: Action) -> None:
    """Apply one action to the real tree or raise StepRejected / Rejected, changing nothing in that case."""
    if isinstance(action, Move):
        src, dst = scope.resolve(action.src), scope.resolve(action.dst)
        if not src.exists:
            raise StepRejected("source missing")
        if src.parts == ():
            raise StepRejected("scope root")
        sp, dp = _parent_fd(scope, src.parts), _parent_fd(scope, dst.parts) if dst.parts else None
        try:
            if dp is None:
                raise StepRejected("destination is the scope root")
            bp.renameat2(sp, src.parts[-1], dp, dst.parts[-1], bp.RENAME_NOREPLACE)
        except OSError as exc:
            raise StepRejected(f"rename refused: {exc.strerror}") from None
        finally:
            os.close(sp)
            if dp is not None:
                os.close(dp)
        return

    if isinstance(action, Mkdir):
        target = scope.resolve(action.path)
        if target.parts == ():
            raise StepRejected("scope root exists")
        pf = _parent_fd(scope, target.parts)
        try:
            os.mkdir(target.parts[-1], 0o777, dir_fd=pf)  # the process umask applies
        except OSError as exc:
            raise StepRejected(f"mkdir refused: {exc.strerror}") from None
        finally:
            os.close(pf)
        return

    if isinstance(action, Copy):
        src, dst = scope.resolve(action.src), scope.resolve(action.dst)
        if not src.exists or src.parts == () or dst.parts == ():
            raise StepRejected("bad source or destination")
        sp, dp = _parent_fd(scope, src.parts), _parent_fd(scope, dst.parts)
        try:
            st = _lstat(sp, src.parts[-1])
            if not stat.S_ISREG(st.st_mode):
                raise StepRejected("source is not a regular file")
            try:
                fd_in = os.open(src.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=sp)
            except OSError as exc:
                raise StepRejected(f"cannot read the source: {exc.strerror}") from None
            try:
                try:
                    fd_out = os.open(dst.parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600, dir_fd=dp)
                except OSError as exc:
                    raise StepRejected(f"cannot create the copy: {exc.strerror}") from None
                try:
                    while True:
                        block = os.read(fd_in, 1 << 20)
                        if not block:
                            break
                        os.write(fd_out, block)
                    os.fchmod(fd_out, stat.S_IMODE(st.st_mode))
                    os.utime(fd_out, ns=(st.st_atime_ns, st.st_mtime_ns))
                finally:
                    os.close(fd_out)
            finally:
                os.close(fd_in)
        finally:
            os.close(sp)
            os.close(dp)
        return

    if isinstance(action, Chmod):
        target = scope.resolve(action.path)
        if not target.exists or target.parts == ():
            raise StepRejected("target missing")
        pf = _parent_fd(scope, target.parts)
        try:
            if not stat.S_ISREG(_lstat(pf, target.parts[-1]).st_mode):
                raise StepRejected("not a regular file")
            try:
                os.chmod(target.parts[-1], action.mode_int, dir_fd=pf)
            except OSError as exc:
                raise StepRejected(f"chmod refused: {exc.strerror}") from None
        finally:
            os.close(pf)
        return

    if isinstance(action, Trash):
        target = scope.resolve(action.path)
        if not target.exists:
            raise StepRejected("source missing")
        if target.parts == ():
            raise StepRejected("scope root")
        pf = _parent_fd(scope, target.parts)
        try:
            doomed: list[tuple[int, str, bool]] = []  # (parent fd to use, name, is_dir), children before parents
            opened: list[int] = []

            def read_through(parent: int, name: str) -> None:
                st = _lstat(parent, name)
                if stat.S_ISDIR(st.st_mode):
                    try:
                        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
                    except OSError as exc:
                        raise StepRejected(f"cannot open folder {name!r}: {exc.strerror}") from None
                    opened.append(fd)
                    try:
                        names = sorted(e.name for e in os.scandir(fd))
                    except OSError as exc:
                        raise StepRejected(f"cannot list folder {name!r}: {exc.strerror}") from None
                    if names and not (os.access(".", os.W_OK | os.X_OK, dir_fd=fd)):
                        raise StepRejected(f"folder {name!r} cannot lose entries")
                    for child in names:
                        read_through(fd, child)
                    doomed.append((parent, name, True))
                elif stat.S_ISREG(st.st_mode):
                    try:
                        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
                    except OSError as exc:
                        raise StepRejected(f"cannot read {name!r}: {exc.strerror}") from None
                    try:
                        while os.read(fd, 1 << 20):
                            pass
                    finally:
                        os.close(fd)
                    doomed.append((parent, name, False))
                else:  # symlink: its text is read with readlink, which needs only search permission
                    os.readlink(name, dir_fd=parent)
                    doomed.append((parent, name, False))

            try:
                if not os.access(".", os.W_OK | os.X_OK, dir_fd=pf):
                    raise StepRejected("the parent folder cannot lose entries")
                read_through(pf, target.parts[-1])
                for parent, name, is_dir in doomed:  # the pre-checks passed; from here a failure is a bug
                    try:
                        os.rmdir(name, dir_fd=parent) if is_dir else os.unlink(name, dir_fd=parent)
                    except OSError as exc:
                        raise AssertionError(f"removal failed after the pre-check passed: {name!r}: {exc}") from None
            finally:
                for fd in opened:
                    os.close(fd)
        finally:
            os.close(pf)
        return

    raise AssertionError(f"reference executor has no rule for {type(action).__name__}")


def try_step(scope: Scope, action: Action) -> tuple[bool, str]:
    """(accepted, why). Rejected from the resolver and StepRejected from the executor both count as a rejection."""
    try:
        execute_step(scope, action)
        return True, ""
    except Rejected as exc:
        return False, exc.rule
    except StepRejected as exc:
        return False, exc.why

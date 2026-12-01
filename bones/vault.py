"""The vault: content-kept trash by id (R12). Design: .kiro/specs/bones-runtime/design.md, "Vault".

`<directory>/<id>/manifest.json` and `<directory>/<id>/data` hold a full copy of one file, symlink or folder tree.
The copy keeps content (SHA-256 per file), the real mode and modification time of every entry (in the manifest; the
copy itself is owner-only), and symlink text. A copy in progress lives in `<id>.partial` and becomes `<id>` only by one
rename after every file and folder is fsynced and the manifest is written, so a `.partial` name is always an orphan.

Capacity is checked BEFORE anything is copied (`R12.vault_capacity`). Retention never removes the copy of a plan that
can still be undone: the caller passes those ids as `protected`.

All writes go through `ioops.Ops`. Standard library only.
"""
from __future__ import annotations

import json
import os
import re
import stat
import time
from dataclasses import dataclass
from typing import Any, Callable

from .errors import Conflict, Rejected
from .ioops import Ops
from .journal import canonical

_ID = re.compile(r"[0-9a-f]{8,64}")
MANIFEST = "manifest.json"
DATA = "data"
PARTIAL = ".partial"


@dataclass(frozen=True)
class VaultItem:
    id: str
    total_bytes: int
    entries: int
    created_ns: int


def _check_id(item_id: str) -> str:
    if not (isinstance(item_id, str) and _ID.fullmatch(item_id)):
        raise Rejected("R12.bad_vault_id", "a vault id is 8 to 64 lowercase hex characters")
    return item_id


class Vault:
    def __init__(self, directory: str, *, ops: Ops | None = None, max_bytes: int | None = None,
                 retention_ns: int | None = None, clock: Callable[[], int] = time.time_ns) -> None:
        if max_bytes is not None and (not isinstance(max_bytes, int) or max_bytes < 0):
            raise ValueError("max_bytes must be a non-negative integer or None")
        self.directory = os.path.abspath(directory)
        self.ops = ops or Ops()
        self.max_bytes = max_bytes
        self.retention_ns = retention_ns
        self._clock = clock

    # --- helpers -------------------------------------------------------------------------------------------------
    def _open_root(self) -> int:
        self.ops.makedirs(self.directory)
        return self.ops.open_dir(self.directory)

    def _path(self, *parts: str) -> str:
        return os.path.join(self.directory, *parts)

    def has(self, item_id: str) -> bool:
        _check_id(item_id)
        return os.path.isdir(self._path(item_id)) and not os.path.islink(self._path(item_id))

    def items(self) -> list[str]:
        try:
            names = os.listdir(self.directory)
        except FileNotFoundError:
            return []
        return sorted(n for n in names if _ID.fullmatch(n) and os.path.isdir(self._path(n)))

    def orphans(self) -> list[str]:
        try:
            names = os.listdir(self.directory)
        except FileNotFoundError:
            return []
        return sorted(n[: -len(PARTIAL)] for n in names if n.endswith(PARTIAL) and _ID.fullmatch(n[: -len(PARTIAL)]))

    def manifest(self, item_id: str) -> dict[str, Any]:
        _check_id(item_id)
        raw = self.ops.read_file(self._path(item_id, MANIFEST))
        if raw is None:
            raise Conflict(f"vault item {item_id} has no manifest", path=item_id)
        return json.loads(raw.decode("ascii"))

    # --- capacity (R12) ------------------------------------------------------------------------------------------
    def used_bytes(self) -> int:
        total = 0
        for item_id in self.items():
            try:
                total += int(self.manifest(item_id)["total_bytes"])
            except (Conflict, ValueError, KeyError):
                continue
        return total

    def free_space(self) -> int:
        self.ops.makedirs(self.directory)
        fd = self.ops.open_dir(self.directory)
        try:
            info = self.ops.statvfs(fd)
        finally:
            os.close(fd)
        return info.f_bavail * info.f_frsize

    def check_capacity(self, needed: int) -> None:
        """Raise Rejected("R12.vault_capacity") unless `needed` more bytes fit under both the configured maximum and the
        file system's free space. Writes nothing."""
        if self.max_bytes is not None and self.used_bytes() + needed > self.max_bytes:
            raise Rejected("R12.vault_capacity", f"the vault would need {self.used_bytes() + needed} bytes; the limit is {self.max_bytes}")
        free = self.free_space()
        if needed > free:
            raise Rejected("R12.vault_capacity", f"the vault needs {needed} bytes but the disk has {free} free")

    # --- stash -----------------------------------------------------------------------------------------------------
    def _measure(self, dir_fd: int, name: str, parts: tuple[str, ...], out: list[dict[str, Any]]) -> None:
        st = self.ops.lstat_at(dir_fd, name)
        entry: dict[str, Any] = {"p": list(parts), "mode": stat.S_IMODE(st.st_mode), "mtime_ns": st.st_mtime_ns}
        if stat.S_ISREG(st.st_mode):
            entry.update(kind="file", size=st.st_size)
            out.append(entry)
        elif stat.S_ISLNK(st.st_mode):
            entry.update(kind="symlink", target=self.ops.readlink_at(dir_fd, name), mode=None)
            out.append(entry)
        elif stat.S_ISDIR(st.st_mode):
            entry.update(kind="dir")
            out.append(entry)
            child = self.ops.open_dir_at(dir_fd, name)
            try:
                for sub in self.ops.listdir(child):
                    self._measure(child, sub, (*parts, sub), out)
            finally:
                os.close(child)
        else:
            raise Rejected("R12.unsupported_object", f"{'/'.join(parts) or name!r} is a special file and cannot be kept in the vault")

    def _copy_into(self, src_fd: int, src_name: str, dst_fd: int, dst_name: str, by_path: dict[tuple[str, ...], dict[str, Any]],
                   parts: tuple[str, ...]) -> None:
        entry = by_path[parts]
        if entry["kind"] == "file":
            digest, size, st = self.ops.copy_file_at(src_fd, src_name, dst_fd, dst_name, final_mode=0o600)
            entry["digest"], entry["size"], entry["mtime_ns"] = digest, size, st.st_mtime_ns
        elif entry["kind"] == "symlink":
            entry["target"] = self.ops.readlink_at(src_fd, src_name)
            self.ops.symlink_at(entry["target"], dst_fd, dst_name)
        else:
            self.ops.mkdir_exact_at(dst_fd, dst_name, 0o700)
            s_child, d_child = self.ops.open_dir_at(src_fd, src_name), self.ops.open_dir_at(dst_fd, dst_name)
            try:
                for sub in self.ops.listdir(s_child):
                    if (*parts, sub) not in by_path:
                        raise Conflict(f"{'/'.join((*parts, sub))!r} appeared while it was being copied", path=sub)
                    self._copy_into(s_child, sub, d_child, sub, by_path, (*parts, sub))
                self.ops.fsync(d_child)
            finally:
                os.close(s_child)
                os.close(d_child)

    def stash(self, item_id: str, parent_fd: int, name: str) -> VaultItem:
        """Copy the object `name` inside the folder `parent_fd` into the vault under `item_id`. The original is NOT removed."""
        _check_id(item_id)
        if os.path.lexists(self._path(item_id)) or os.path.lexists(self._path(item_id + PARTIAL)):
            raise Conflict(f"vault id {item_id} is already in use", path=item_id)
        measured: list[dict[str, Any]] = []
        self._measure(parent_fd, name, (), measured)
        needed = sum(e["size"] for e in measured if e["kind"] == "file")
        self.check_capacity(needed)  # before anything is written
        by_path = {tuple(e["p"]): e for e in measured}

        root_fd = self._open_root()
        try:
            partial = item_id + PARTIAL
            self.ops.mkdir_exact_at(root_fd, partial, 0o700)
            item_fd = self.ops.open_dir_at(root_fd, partial)
            try:
                self._copy_into(parent_fd, name, item_fd, DATA, by_path, ())
                entries = [by_path[tuple(e["p"])] for e in measured]
                total = sum(e.get("size", 0) for e in entries if e["kind"] == "file")
                created = self._clock()
                body = {"v": 1, "id": item_id, "created_ns": created, "total_bytes": total, "entries": entries}
                self.ops.write_atomic(self._path(partial, MANIFEST), canonical(body) + b"\n")
                self.ops.fsync(item_fd)
            finally:
                os.close(item_fd)
            self.ops.rename_noreplace(root_fd, partial, root_fd, item_id)
            self.ops.fsync(root_fd)
        finally:
            os.close(root_fd)
        return VaultItem(item_id, total, len(entries), created)

    # --- verify and restore ---------------------------------------------------------------------------------------
    def verify(self, item_id: str) -> list[str]:
        """Compare the stored copy with its manifest. Returns problems (empty list = intact). Writes nothing."""
        _check_id(item_id)
        try:
            manifest = self.manifest(item_id)
        except (Conflict, ValueError) as exc:
            return [f"manifest unreadable: {exc}"]
        problems: list[str] = []
        base = self._path(item_id, DATA)
        expected = {tuple(e["p"]): e for e in manifest["entries"]}
        seen: set[tuple[str, ...]] = set()

        def walk(path: str, parts: tuple[str, ...]) -> None:
            seen.add(parts)
            entry = expected.get(parts)
            label = "/".join(parts) or "."
            if entry is None:
                problems.append(f"{label}: not in the manifest")
                return
            try:
                st = os.lstat(path)
            except FileNotFoundError:
                problems.append(f"{label}: missing")
                return
            if entry["kind"] == "file":
                if not stat.S_ISREG(st.st_mode):
                    problems.append(f"{label}: is not a regular file")
                    return
                import hashlib
                h = hashlib.sha256()
                with open(path, "rb") as f:
                    for block in iter(lambda: f.read(1 << 20), b""):
                        h.update(block)
                if h.hexdigest() != entry["digest"] or st.st_size != entry["size"]:
                    problems.append(f"{label}: content differs from the manifest")
            elif entry["kind"] == "symlink":
                if not stat.S_ISLNK(st.st_mode) or os.readlink(path) != entry["target"]:
                    problems.append(f"{label}: link differs from the manifest")
            else:
                if not stat.S_ISDIR(st.st_mode):
                    problems.append(f"{label}: is not a folder")
                    return
                for sub in sorted(os.listdir(path)):
                    walk(os.path.join(path, sub), (*parts, sub))

        walk(base, ())
        problems.extend(f"{'/'.join(p) or '.'}: listed in the manifest but missing" for p in expected if p not in seen)
        return problems

    def _restore_into(self, vault_dir_fd: int, vault_name: str, dst_fd: int, dst_name: str, parts: tuple[str, ...],
                      by_path: dict[tuple[str, ...], dict[str, Any]]) -> None:
        entry = by_path[parts]
        if entry["kind"] == "file":
            self.ops.copy_file_at(vault_dir_fd, vault_name, dst_fd, dst_name, final_mode=entry["mode"])
            child = self.ops.open_read_at(dst_fd, dst_name)
            try:
                self.ops.utime_fd(child, entry["mtime_ns"])
            finally:
                os.close(child)
        elif entry["kind"] == "symlink":
            self.ops.symlink_at(entry["target"], dst_fd, dst_name)
            self.ops.utime_at(dst_fd, dst_name, entry["mtime_ns"])
        else:
            self.ops.mkdir_exact_at(dst_fd, dst_name, 0o700)
            v_child, d_child = self.ops.open_dir_at(vault_dir_fd, vault_name), self.ops.open_dir_at(dst_fd, dst_name)
            try:
                for sub in self.ops.listdir(v_child):
                    self._restore_into(v_child, sub, d_child, sub, (*parts, sub), by_path)
                self.ops.fsync(d_child)
            finally:
                os.close(v_child)
                os.close(d_child)
            self.ops.utime_at(dst_fd, dst_name, entry["mtime_ns"])  # after the children, which changed it
            self.ops.chmod_at(dst_fd, dst_name, entry["mode"])

    def restore(self, item_id: str, parent_fd: int, name: str) -> None:
        """Put the stored object back as `name` in `parent_fd`. Never overwrites: Conflict when the name is taken.
        Built under a temporary name and moved into place in one rename, so a failure leaves nothing half-restored."""
        _check_id(item_id)
        problems = self.verify(item_id)
        if problems:
            raise Conflict(f"the vault copy {item_id} is damaged: {'; '.join(problems[:3])}", path=item_id)
        manifest = self.manifest(item_id)
        by_path = {tuple(e["p"]): e for e in manifest["entries"]}
        tmp = f".bones-restore-{item_id}"
        try:
            self.ops.lstat_at(parent_fd, tmp)
            self.ops.remove_tree_at(parent_fd, tmp)  # litter from an interrupted restore
        except FileNotFoundError:
            pass
        item_fd = self.ops.open_dir(self._path(item_id))
        try:
            try:
                self._restore_into(item_fd, DATA, parent_fd, tmp, (), by_path)
                self.ops.rename_noreplace(parent_fd, tmp, parent_fd, name)
            except BaseException as exc:
                try:
                    self.ops.remove_tree_at(parent_fd, tmp)
                except OSError:
                    pass
                if isinstance(exc, FileExistsError):
                    raise Conflict(f"{name!r} is occupied; nothing was restored", path=name) from None
                raise
        finally:
            os.close(item_fd)
        self.ops.fsync(parent_fd)

    # --- removal ---------------------------------------------------------------------------------------------------
    def discard(self, item_id: str) -> None:
        _check_id(item_id)
        root_fd = self._open_root()
        try:
            for name in (item_id, item_id + PARTIAL):
                try:
                    self.ops.remove_tree_at(root_fd, name)
                except FileNotFoundError:
                    pass
            self.ops.fsync(root_fd)
        finally:
            os.close(root_fd)

    def remove_orphans(self) -> list[str]:
        """Delete every `.partial` copy (a crash or failure left it). Returns the ids removed."""
        removed = self.orphans()
        for item_id in removed:
            self.discard(item_id)
        return removed

    def purge_expired(self, protected: set[str] | frozenset[str] = frozenset()) -> list[str]:
        """Delete items older than the retention setting, except `protected` ones (plans that can still be undone)."""
        if self.retention_ns is None:
            return []
        now, purged = self._clock(), []
        for item_id in self.items():
            if item_id in protected:
                continue
            try:
                created = int(self.manifest(item_id)["created_ns"])
            except (Conflict, ValueError, KeyError):
                continue
            if now - created > self.retention_ns:
                self.discard(item_id)
                purged.append(item_id)
        return purged

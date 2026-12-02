"""Dry-run simulator (R3): predict the state a plan would leave, without touching the disk.

`simulate_step(snapshot, action)` returns the predicted snapshot or raises `Rejected` naming the rule; `simulate_plan`
applies a plan step by step and stops at the first rejection. It works on `fsstate.Snapshot` values only.

Parity with the real executor is the point (R3). The earlier prototype's simulator refused `..` by a different rule
than the executor and nobody saw the disagreement. So:
  * path resolution is `Snapshot.resolve`, which implements the same rules as `Scope.resolve` (checked against it
    in tests/properties/test_p2_* on trees full of symlinks, `..`, sibling names and long names);
  * the preconditions below are the ones the executor must enforce, written down once (CONTRACT section 2);
  * permission rules follow the kernel for an ordinary user: changing a folder's entries needs write and search
    permission on it; copying a file needs read permission on it. They are off when `enforce_permissions` is False
    (the default is "on unless the process runs as root", because root bypasses permission bits).

Predicted snapshots carry no modification times (`mtime_ns=None`): E1 and E2 can be compared, E3 cannot.

Limits: the umask is an input (new folders get 0o777 & ~umask); setgid inheritance, ACLs, quotas, full disks and
other processes are not modelled (CONTRACT section 10). Vault capacity (R12) is checked by the engine, not here.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from .actions import Action, Chmod, Copy, Mkdir, Move, Plan, Trash
from .errors import Rejected
from .fsstate import Entry, Parts, Snapshot, rel_of

DEFAULT_UMASK = 0o022


def default_enforce_permissions() -> bool:
    return os.geteuid() != 0


@dataclass(frozen=True)
class StepResult:
    index: int
    accepted: bool
    rule: str | None = None
    message: str = ""


@dataclass(frozen=True)
class Simulation:
    steps: tuple[StepResult, ...]       # one per step looked at; the last one is the rejected step, if any
    states: tuple[Snapshot, ...]        # the predicted state after each ACCEPTED step
    initial: Snapshot

    @property
    def ok(self) -> bool:
        return all(s.accepted for s in self.steps)

    @property
    def failed_step(self) -> int | None:
        return next((s.index for s in self.steps if not s.accepted), None)

    @property
    def final(self) -> Snapshot:
        """State after the last accepted step (the initial state if step 0 was rejected)."""
        return self.states[-1] if self.states else self.initial


def _need(entry: Entry | None, bits: int, enforce: bool) -> bool:
    return not enforce or (entry is not None and entry.mode is not None and entry.mode & bits == bits)


def _require_dir_access(snap: Snapshot, parts: Parts, bits: int, enforce: bool, what: str) -> None:
    entry = snap.get(parts)
    if entry is None or entry.kind != "dir":
        raise Rejected("R3.parent_not_a_directory", f"{what} is not a folder")
    if not _need(entry, bits, enforce):
        raise Rejected("R3.permission_denied", f"{what} does not allow this change")


def _destination_parent(snap: Snapshot, dst_parts: Parts, enforce: bool) -> Parts:
    parent = dst_parts[:-1]
    entry = snap.get(parent)
    if entry is None:
        raise Rejected("R3.parent_missing", f"the folder {rel_of(parent)!r} does not exist")
    _require_dir_access(snap, parent, 0o300, enforce, f"folder {rel_of(parent)!r}")
    return parent


def _rekey(snap: Snapshot, old: Parts, new: Parts) -> Snapshot:
    n = len(old)
    entries: dict[Parts, Entry] = {}
    for parts, entry in snap.entries.items():
        if parts[:n] == old:
            entries[(*new, *parts[n:])] = entry
        else:
            entries[parts] = entry
    return Snapshot(entries)


def _with(snap: Snapshot, changes: Mapping[Parts, Entry | None]) -> Snapshot:
    entries = dict(snap.entries)
    for parts, entry in changes.items():
        if entry is None:
            entries.pop(parts, None)
        else:
            entries[parts] = entry
    return Snapshot(entries)


def check_protected(protected: tuple[Parts, ...], action: Action, resolve) -> None:
    """R2 / R17: refuse a step that reaches a protected path. `resolve(rel)` returns an object with `.parts` (the path after
    the scope's own symlink rules), so a link, `..` or redundant slashes cannot hide the target. A step is refused when a path
    it names is a protected path or lies beneath one, and also when it would MOVE or TRASH a folder that contains a protected
    path (that would carry the protected object away). Components are compared one by one, never as string prefixes.
    The simulator and the executor call this same function (R3)."""
    carries = isinstance(action, (Move, Trash))
    for name in ("src", "dst", "path"):
        rel = getattr(action, name, None)
        if rel is None:
            continue
        parts = resolve(rel).parts
        for guarded in protected:
            if parts[:len(guarded)] == guarded:
                raise Rejected("R2.protected_path", f"{rel[:80]!r} is, or is inside, the protected path {rel_of(guarded)!r}")
            if name != "dst" and carries and parts and len(parts) < len(guarded) and guarded[:len(parts)] == parts:   # the root: R3.is_scope_root says it better
                raise Rejected("R2.protected_path", f"{rel[:80]!r} contains the protected path {rel_of(guarded)!r}")


def simulate_step(snapshot: Snapshot, action: Action, *, umask: int = DEFAULT_UMASK,
                  enforce_permissions: bool | None = None, protected: tuple[Parts, ...] = ()) -> Snapshot:
    enforce = default_enforce_permissions() if enforce_permissions is None else enforce_permissions
    base = snapshot.without_mtimes()
    where = lambda rel: snapshot.resolve(rel, enforce)  # noqa: E731
    if protected:
        check_protected(protected, action, where)

    if isinstance(action, Move):
        src, dst = where(action.src), where(action.dst)
        if not src.exists:
            raise Rejected("R3.source_missing", f"{action.src!r} does not exist")
        if src.parts == ():
            raise Rejected("R3.is_scope_root", "the scope root cannot be moved")
        if dst.exists:
            raise Rejected("R3.destination_exists", f"{action.dst!r} already exists")
        if dst.parts[:len(src.parts)] == src.parts:
            raise Rejected("R3.into_itself", "a folder cannot be moved into itself")
        src_parent = src.parts[:-1]
        _require_dir_access(snapshot, src_parent, 0o300, enforce, f"folder {rel_of(src_parent)!r}")
        dst_parent = _destination_parent(snapshot, dst.parts, enforce)
        moved = snapshot.get(src.parts)
        if enforce and moved is not None and moved.kind == "dir" and dst_parent != src_parent and not _need(moved, 0o200, True):
            raise Rejected("R3.permission_denied", "a folder without write permission cannot change parent")
        return _rekey(base, src.parts, dst.parts)

    if isinstance(action, Mkdir):
        target = where(action.path)
        if target.exists:
            raise Rejected("R3.destination_exists", f"{action.path!r} already exists")
        _destination_parent(snapshot, target.parts, enforce)
        return _with(base, {target.parts: Entry("dir", mode=0o777 & ~umask)})

    if isinstance(action, Trash):
        target = where(action.path)
        if not target.exists:
            raise Rejected("R3.source_missing", f"{action.path!r} does not exist")
        if target.parts == ():
            raise Rejected("R3.is_scope_root", "the scope root cannot be trashed")
        _require_dir_access(snapshot, target.parts[:-1], 0o300, enforce, f"folder {rel_of(target.parts[:-1])!r}")
        for parts in snapshot.subtree(target.parts):  # the executor copies everything into the vault, then removes it
            entry = snapshot.entries[parts]
            if entry.kind == "file" and not _need(entry, 0o400, enforce):
                raise Rejected("R3.permission_denied", f"{rel_of(parts)!r} cannot be read")
            if entry.kind == "dir":
                # list it (read); if it has children also enter them (search) and remove them (write)
                needed = 0o700 if any(True for _ in snapshot.children(parts)) else 0o400
                if not _need(entry, needed, enforce):
                    raise Rejected("R3.permission_denied", f"folder {rel_of(parts)!r} cannot be emptied")
        doomed = set(snapshot.subtree(target.parts))
        return Snapshot({p: e for p, e in base.entries.items() if p not in doomed})

    if isinstance(action, Copy):
        src, dst = where(action.src), where(action.dst)
        if not src.exists:
            raise Rejected("R3.source_missing", f"{action.src!r} does not exist")
        source = snapshot.get(src.parts)
        if source is None or source.kind != "file":
            raise Rejected("R3.not_a_regular_file", "only regular files can be copied")
        if dst.exists:
            raise Rejected("R3.destination_exists", f"{action.dst!r} already exists")
        if not _need(source, 0o400, enforce):
            raise Rejected("R3.permission_denied", f"{action.src!r} cannot be read")
        _destination_parent(snapshot, dst.parts, enforce)
        return _with(base, {dst.parts: Entry("file", mode=source.mode, size=source.size, digest=source.digest)})

    if isinstance(action, Chmod):
        target = where(action.path)
        if not target.exists:
            raise Rejected("R3.source_missing", f"{action.path!r} does not exist")
        entry = snapshot.get(target.parts)
        if entry is None or entry.kind != "file":
            raise Rejected("R3.not_a_regular_file", "only regular files can be changed with chmod")
        return _with(base, {target.parts: Entry("file", mode=action.mode_int, size=entry.size, digest=entry.digest)})

    raise Rejected("R1.unknown_op", f"the simulator has no rule for {type(action).__name__}")


def simulate_plan(snapshot: Snapshot, plan: Plan, *, umask: int = DEFAULT_UMASK,
                  enforce_permissions: bool | None = None, protected: tuple[Parts, ...] = ()) -> Simulation:
    """Apply the plan step by step on predicted snapshots. Stops at the first rejected step."""
    steps: list[StepResult] = []
    states: list[Snapshot] = []
    current = snapshot
    for index, action in enumerate(plan.actions):
        try:
            current = simulate_step(current, action, umask=umask, enforce_permissions=enforce_permissions, protected=protected)
        except Rejected as exc:
            steps.append(StepResult(index, False, exc.rule, exc.message))
            break
        steps.append(StepResult(index, True))
        states.append(current)
    return Simulation(tuple(steps), tuple(states), snapshot)

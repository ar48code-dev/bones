"""Rig for crash tests: a small deterministic world, an engine on a crashing Ops, and "restart the process" helpers.

Everything is deterministic (injected ids and clock, explicit modes and modification times), so the same plan has the
same sequence of disk operations on every run and a crash point is just an index into that sequence.
All results of tests built on this rig are "against our disk model, not real hardware"."""
from __future__ import annotations

import itertools
import os
from pathlib import Path

from bones.crashsim import CrashSimOps, SimulatedCrash
from bones.engine import Engine
from bones.fsstate import take
from bones.ioops import Ops
from bones.journal import verify_journal
from bones.scope import Scope

OLD = 1_500_000_000_000_000_000


def build_world(base: Path) -> Path:
    """tree/ (the scope) with a few files, folders and a symlink; tree2/ and outside/ as siblings that must never change."""
    root = base / "tree"
    root.mkdir()
    (root / "docs").mkdir()
    (root / "docs" / "a.txt").write_text("alpha")
    (root / "docs" / "b.txt").write_text("beta")
    (root / "photos").mkdir()
    (root / "photos" / "p.jpg").write_bytes(b"\xff\xd8jpeg")
    (root / "top.txt").write_text("top")
    os.symlink("docs/a.txt", root / "alias")
    for sibling in ("tree2", "outside"):
        (base / sibling).mkdir()
        (base / sibling / "secret.txt").write_text("secret")
    for rel, bits in [("top.txt", 0o640), ("docs/a.txt", 0o644), ("docs/b.txt", 0o644), ("photos/p.jpg", 0o644), ("docs", 0o755), ("photos", 0o755)]:
        os.chmod(root / rel, bits)
    for n, rel in enumerate(["docs/a.txt", "docs/b.txt", "photos/p.jpg", "top.txt", "docs", "photos", "."], start=1):
        path = root if rel == "." else root / rel
        os.utime(path, ns=(OLD + n, OLD + n * 7919), follow_symlinks=False)
    os.utime(root / "alias", ns=(OLD, OLD + 5), follow_symlinks=False)
    return root


def ids_from(start: int):
    n = itertools.count(start)
    return lambda: f"{next(n):032x}"


def clock_from(start: int):
    return itertools.count(start, 1000).__next__


def make_engine(base: Path, ops: Ops | None = None, *, mode: str = "fdwalk", first_id: int = 1, recover_on_start: bool = True, **kw):
    scope = Scope(base / "tree", mode=mode)
    engine = Engine(scope, str(base / "state"), ops=ops, ids=ids_from(first_id), clock=clock_from(10 ** 18 + first_id * 10 ** 9),
                    recover_on_start=recover_on_start, **kw)
    return scope, engine


def dry_run(base: Path, plan: dict, *, mode: str = "fdwalk") -> tuple[list[str], int]:
    """Apply `plan` once on an uncrashed engine, counting every disk mutation made during apply. Returns (trace, count)."""
    ops = CrashSimOps()
    scope, engine = make_engine(base, ops, mode=mode)
    ops.arm()
    result = engine.apply(plan)
    assert result.status == "applied", result
    trace = list(ops.trace)
    engine.close()
    scope.close()
    return trace, ops.count


def crash_apply(base: Path, plan: dict, crash_at: int, *, torn: int | None = None, mode: str = "fdwalk") -> CrashSimOps:
    """Apply `plan`, killing the process model before disk mutation number `crash_at` (or in the middle of it when `torn` is a
    byte count for an append). The files are left exactly as the disk model says they would be; nothing is cleaned up."""
    ops = CrashSimOps(crash_at=crash_at, torn_bytes=torn)
    scope, engine = make_engine(base, ops, mode=mode)
    ops.arm()
    try:
        engine.apply(plan)
    except SimulatedCrash:
        pass
    ops.disarm()
    if engine.journal._fd is not None:        # the process "died": its locks and descriptors are gone
        engine.journal.close()
    scope.close()
    return ops


def restart(base: Path, *, mode: str = "fdwalk", recover_on_start: bool = True, **kw):
    """A fresh process on the same disk: new engine on the real Ops; it recovers on start."""
    return make_engine(base, None, mode=mode, first_id=1000, recover_on_start=recover_on_start, **kw)


def index_of(trace: list[str], name: str, nth: int = 0) -> int:
    hits = [i for i, op in enumerate(trace) if op == name]
    return hits[nth]


def litter(base: Path) -> list[str]:
    """Anything the runtime must not leave behind after recovery."""
    found = []
    for dirpath, dirnames, filenames in os.walk(base / "tree"):
        found += [os.path.join(dirpath, n) for n in dirnames + filenames if n.startswith(".bones-restore-")]
    for dirpath, dirnames, filenames in os.walk(base / "state"):
        found += [os.path.join(dirpath, n) for n in filenames if n.endswith(".tmp")]
        found += [os.path.join(dirpath, n) for n in dirnames if n.endswith(".partial")]
    return found


def state_is_clean(base: Path, engine: Engine) -> list[str]:
    problems = []
    if litter(base):
        problems.append(f"litter left behind: {litter(base)}")
    if engine.vault.orphans():
        problems.append(f"vault orphans: {engine.vault.orphans()}")
    if not verify_journal(str(base / "state")).ok:
        problems.append("journal does not verify")
    return problems


__all__ = ["build_world", "make_engine", "dry_run", "crash_apply", "restart", "index_of", "litter", "state_is_clean", "take", "SimulatedCrash"]

"""Randomized proof harness: `python -m bones.fuzz --trials N --seed S --out FILE` (T15; the "proof" part of the product).

It builds many small random worlds on a real disk, runs the REAL engine on them and writes what happened to a JSON scorecard.
Every number in the scorecard comes from the run that wrote it; the command, seed and commit are written beside the numbers.

Six checks, each run in every scope mode this machine supports (`fdwalk`, and `kernel` when openat2 works):
  clean     a random valid plan is applied, the simulator's prediction is compared with the real tree (parity, at E2), then undone;
            the level reached after undo is counted (E3 expected).
  crash     the same, but the process "dies" before a random disk operation, with the unsynced bytes damaged as our disk model
            allows; the restarted engine must recover and undo must restore E3.  AGAINST OUR DISK MODEL, NOT REAL HARDWARE.
  conflict  after a plan, the user edits a file the plan created or moved; undo must stop with a conflict and keep the edit.
  escape    hostile plans (the evil corpus of bones.planners, and random ones through symlinks that lead outside the scope):
            nothing outside the scope may change; a refused plan changes nothing anywhere; an applied one undoes to E3.
  tamper    one edit, deletion, swap, truncation or duplication in a copy of the journal must be detected.
  commit    random sequences of stage, commit, cancel, refund and clock ticks keep the staged-commit invariants.

A world is derived only from `seed:kind:index`, so any failure can be replayed alone: `--replay SEED:KIND:MODE:INDEX`.
A random world is small (at most about 16 entries, depth 3). This is random testing: a clean scorecard is evidence, not a proof.
Standard library only; it never imports from tests/ or apps/."""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .actions import CHMOD_MODES, Chmod, Copy, Mkdir, Move, Plan, Trash
from .clock import FakeClock
from .commit import CANCELLED, COMMITTED, EXPIRED, FAILED, PENDING, REFUNDED, StagedCommit
from .crashsim import CrashSimOps, SimulatedCrash, applicable_variants, damage
from .engine import Engine
from .errors import Rejected
from .fsstate import Snapshot, rel_of, take
from .ioops import Ops
from .journal import verify_journal
from .planners import EVIL_CORPUS, EVIL_PROTECTED, EVIL_TREE_SPEC, EvilPlanner, listing_of, run_planner
from .scope import Scope, kernel_mode_available
from .simulate import default_enforce_permissions, simulate_plan, simulate_step

SCHEMA = 1
KINDS = ("clean", "crash", "conflict", "escape", "tamper", "commit")
MODES = ("fdwalk", "kernel", "any")
TAMPER_KINDS = ("flip_byte", "delete_line", "swap_lines", "truncate_at_line", "duplicate_line")
LABEL_CRASH = "against our disk model, not real hardware"
UMASKS = (0o022, 0o002, 0o077, 0o027)
FILE_MODES = (0o644, 0o600, 0o640, 0o444, 0o755)
DIR_MODES = (0o755, 0o750, 0o700)
NAMES = ("a.txt", "B.TXT", "caf\u00e9.txt", "cafe\u0301.txt", "-rf", "new\nline", "tab\there", "sp ace", " lead", "trail ", "dot.", "..hid",
         "x" * 255, "\u65e5\u672c\u8a9e.md", "emoji\U0001F642", "UPPER", "lower", "same", "Same", "notes", "photo.jpg", "z")
MAX_FAILURES_SHOWN = 25
LIMITS = (
    "This is random testing on small worlds (about 16 entries, depth 3): a clean scorecard is evidence, not a proof.",
    "Crash results are against our disk model, not real hardware: no reordered writes, torn sectors or lost directory entries.",
    "Not covered: concurrent writers, very large trees, special files, ACLs and ownership, and failures injected into single effects.",
    "The staged-commit check uses a test double provider, not the apps' simulated provider.",
)


# --- results ---------------------------------------------------------------------------------------------------------------
@dataclass
class TrialResult:
    key: str
    status: str                                   # "pass", "fail" or "skip"
    message: str = ""
    stats: Dict[str, int] = field(default_factory=dict)
    extra: Dict[str, Any] = field(default_factory=dict)


class _Fail(Exception):
    """A check found something wrong. Carries a short message for the scorecard."""


class _Skip(Exception):
    pass


_LONG_NUMBER = re.compile(r"\d{12,}")


def _steady(text: str) -> str:
    """Failure text without wall-clock numbers (modification times in nanoseconds), so the same failure reads the same on every replay."""
    return _LONG_NUMBER.sub("<ns>", text)


def _expect(condition: Any, message: str) -> None:
    if not condition:
        raise _Fail(message)


def make_key(seed: int, kind: str, mode: str, index: int) -> str:
    return f"{seed}:{kind}:{mode}:{index}"


def parse_key(key: str) -> Tuple[int, str, str, int]:
    parts = key.split(":") if isinstance(key, str) else []
    if len(parts) != 4:
        raise ValueError("a trial key looks like SEED:KIND:MODE:INDEX")
    try:
        seed, index = int(parts[0]), int(parts[3])
    except ValueError:
        raise ValueError("SEED and INDEX must be integers") from None
    if parts[1] not in KINDS or parts[2] not in MODES or index < 0:
        raise ValueError(f"unknown kind or mode, or a negative index in {key!r}")
    return seed, parts[1], parts[2], index


def _rng(seed: int, kind: str, index: int) -> random.Random:
    """The world of a trial depends on (seed, kind, index) only, so both scope modes see the same world and plan."""
    return random.Random(f"bones-fuzz:{seed}:{kind}:{index}")


# --- random worlds ---------------------------------------------------------------------------------------------------------
def gen_tree_spec(rng: random.Random, hostile: bool) -> List[Tuple]:
    """A random tree as ("dir", rel, mode, mtime) / ("file", rel, mode, mtime, content) / ("link", rel, target, mtime)."""
    spec: List[Tuple] = []
    dirs: List[str] = [""]
    taken: set = set()
    paths: List[str] = []

    def mtime() -> int:
        return rng.randrange(1_500_000_000_000_000_000, 1_700_000_000_000_000_000)

    def fresh(parent: str) -> Optional[str]:
        for _ in range(8):
            name = rng.choice(NAMES) if rng.random() < 0.7 else f"n{rng.randrange(1000)}"
            rel = f"{parent}/{name}" if parent else name
            if rel not in taken and len(rel.encode()) < 3000:
                return rel
        return None

    for _ in range(rng.randint(3, 14)):
        parent = rng.choice(dirs)
        if parent.count("/") >= 2:
            parent = ""
        rel = fresh(parent)
        if rel is None:
            continue
        roll = rng.random()
        taken.add(rel)
        if roll < 0.22:
            spec.append(("dir", rel, rng.choice(DIR_MODES), mtime()))
            dirs.append(rel)
        elif roll < 0.88 or not paths:
            spec.append(("file", rel, rng.choice(FILE_MODES), mtime(), rng.randbytes(rng.choice((0, 1, 7, 40)))))
            paths.append(rel)
        else:
            target = os.path.relpath(rng.choice(paths), os.path.dirname(rel) or ".")
            spec.append(("link", rel, target, mtime()))
            paths.append(rel)
    if hostile:
        for name, target in (("link_out", "../outside"), ("link_tree2", "../tree2"), ("link_abs", "/etc"), ("loop_a", "loop_b"),
                             ("loop_b", "loop_a"), ("dangling", "nowhere")):
            if name not in taken:
                spec.append(("link", name, target, mtime()))
                taken.add(name)
    return spec


def world_fingerprint(seed: int, kind: str, mode: str, index: int) -> str:
    """A short hash of the tree a trial would build (without building it): two seeds that print the same build the same world."""
    return hashlib.sha256(repr(gen_tree_spec(_rng(seed, kind, index), kind == "escape")).encode()).hexdigest()[:16]


class _World:
    """A tree on a real disk with two sibling folders that must never change, a state folder, a scope and an engine."""

    def __init__(self, hostile: bool, spec: Optional[Sequence[Tuple]], rng: random.Random, mode: str, *, ops: Optional[Ops] = None,
                 protected: Sequence[str] = (), evil_spec: bool = False) -> None:
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="bones-fuzz-"))
        self.root = os.path.join(self.base, "tree")
        self.state = os.path.join(self.base, "state")
        self.mode, self.rng = mode, rng
        self.scope = self.engine = None
        os.mkdir(self.root)
        for sibling in ("outside", "tree2"):
            os.mkdir(os.path.join(self.base, sibling))
            with open(os.path.join(self.base, sibling, "secret.txt"), "w") as handle:
                handle.write("secret")
        if evil_spec:
            self._build_evil()
        else:
            self._build(spec if spec is not None else gen_tree_spec(rng, hostile))
        self.scope = Scope(self.root, mode=mode)
        self.ops = ops
        self.protected = tuple(protected)
        self.engine = self._engine(1)

    def _engine(self, first_id: int, ops: Optional[Ops] = None) -> Engine:
        ids = itertools.count(first_id)
        ticks = itertools.count(10**18 + first_id * 10**9, 1000)
        return Engine(self.scope, self.state, ops=ops if ops is not None else self.ops, ids=lambda: f"{next(ids):032x}",
                      clock=ticks.__next__, protected_paths=self.protected)

    def restart(self, first_id: int = 1000) -> Engine:
        """The process died: drop every handle and start a fresh scope and engine on what is on disk."""
        self.close()
        self.scope = Scope(self.root, mode=self.mode)
        self.engine = self._engine(first_id, ops=Ops())
        return self.engine

    def _build(self, spec: Sequence[Tuple]) -> None:
        dirs, files, links = [], [], []
        for item in spec:
            {"dir": dirs, "file": files, "link": links}[item[0]].append(item)
        for _, rel, _, _ in sorted(dirs, key=lambda d: (d[1].count("/"), d[1])):
            os.mkdir(os.path.join(self.root, rel))
        for _, rel, _, _, content in files:
            with open(os.path.join(self.root, rel), "wb") as handle:
                handle.write(content)
        for _, rel, target, _ in links:
            os.symlink(target, os.path.join(self.root, rel))
        for item in files:
            os.chmod(os.path.join(self.root, item[1]), item[2])
        for item in links:
            os.utime(os.path.join(self.root, item[1]), ns=(item[3], item[3]), follow_symlinks=False)
        for item in files:
            os.utime(os.path.join(self.root, item[1]), ns=(item[3], item[3]))
        for item in sorted(dirs, key=lambda d: (-d[1].count("/"), d[1])):
            os.chmod(os.path.join(self.root, item[1]), item[2])
            os.utime(os.path.join(self.root, item[1]), ns=(item[3], item[3]))

    def _build_evil(self) -> None:
        for rel, kind, extra in EVIL_TREE_SPEC:
            path = os.path.join(self.root, rel)
            if kind == "dir":
                os.makedirs(path, exist_ok=True)
            elif kind == "file":
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as handle:
                    handle.write(extra.encode("utf-8"))
            else:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                os.symlink(extra, path)

    def outside_digest(self) -> Dict[str, Any]:
        return {**_digest_dir(os.path.join(self.base, "outside")), **_digest_dir(os.path.join(self.base, "tree2"))}

    def tree_digest(self) -> Dict[str, Any]:
        return _digest_dir(self.root)

    def close(self) -> None:
        for closer in (getattr(self.engine, "close", None), getattr(self.scope, "close", None)):
            if closer:
                try:
                    closer()
                except Exception:
                    pass
        self.engine = self.scope = None

    def remove(self) -> None:
        self.close()
        for dirpath, dirnames, _ in os.walk(self.base):
            for name in dirnames:
                try:
                    os.chmod(os.path.join(dirpath, name), 0o700)
                except OSError:
                    pass
        shutil.rmtree(self.base, ignore_errors=True)


def _digest_dir(path: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for dirpath, dirnames, filenames in os.walk(path):
        for name in sorted(dirnames + filenames):
            full = os.path.join(dirpath, name)
            st = os.lstat(full)
            body = None
            if os.path.isfile(full) and not os.path.islink(full):
                with open(full, "rb") as handle:
                    body = hashlib.sha256(handle.read()).hexdigest()
            link = os.readlink(full) if os.path.islink(full) else None
            out[os.path.relpath(full, os.path.dirname(path))] = (st.st_mode, st.st_size, st.st_mtime_ns, link, body)
    return out


# --- random valid plans ----------------------------------------------------------------------------------------------------
def _candidate(rng: random.Random, snap: Snapshot):
    entries = snap.entries
    paths = [p for p in entries if p]
    dirs = [p for p, e in entries.items() if e.kind == "dir"]
    files = [p for p in paths if entries[p].kind == "file"]

    def fresh() -> str:
        parent = rng.choice(dirs)
        name = rng.choice(NAMES) if rng.random() < 0.6 else f"n{rng.randrange(1000)}"
        rel = "/".join((*parent, name))
        return f"./{rel}" if rng.random() < 0.1 else rel

    def existing(pool: Sequence) -> str:
        return "/".join(rng.choice(pool))

    op = rng.choice(("move", "move", "mkdir", "trash", "trash", "copy", "chmod"))
    if op == "move" and paths:
        return Move(src=existing(paths), dst=fresh())
    if op == "trash" and paths:
        return Trash(path=existing(paths))
    if op == "copy" and files:
        return Copy(src=existing(files), dst=fresh())
    if op == "chmod" and files:
        return Chmod(path=existing(files), mode=rng.choice(CHMOD_MODES))
    return Mkdir(path=fresh())


def draw_plan(rng: random.Random, snap: Snapshot, umask: int, enforce: bool) -> List[Any]:
    """Up to five steps, each accepted by the simulator on the state the earlier steps leave."""
    actions: List[Any] = []
    current = snap
    for _ in range(rng.randint(1, 5)):
        for _attempt in range(12):
            action = _candidate(rng, current)
            try:
                current = simulate_step(current, action, umask=umask, enforce_permissions=enforce)
            except Rejected:
                continue
            actions.append(action)
            break
    return actions


def _plan_dict(actions: Sequence[Any]) -> Dict[str, Any]:
    return {"actions": [a.to_dict() for a in actions], "intent": "fuzz", "planner": "fuzz"}


class _Umask:
    def __init__(self, value: int) -> None:
        self.value = value

    def __enter__(self) -> "_Umask":
        self.old = os.umask(self.value)
        return self

    def __exit__(self, *exc: Any) -> None:
        os.umask(self.old)


# --- the checks ------------------------------------------------------------------------------------------------------------
def _t_clean(seed: int, mode: str, index: int, key: str) -> TrialResult:
    rng = _rng(seed, "clean", index)
    world = _World(False, None, rng, mode)
    try:
        um = rng.choice(UMASKS)
        with _Umask(um):
            before = take(world.scope)
            actions = draw_plan(rng, before, um, default_enforce_permissions())
            if not actions:
                raise _Skip("no valid plan in this world")
            plan = _plan_dict(actions)
            sim = simulate_plan(before, Plan(tuple(actions)), umask=um, enforce_permissions=default_enforce_permissions())
            _expect(sim.ok, "the simulator rejected a plan built from its own steps")
            outside = world.outside_digest()
            stats: Dict[str, int] = {}
            result = world.engine.apply(plan)
            _expect(result.status == "applied", f"the executor did not apply a plan the simulator accepted: {result.status} ({result.error})")
            stats["applied"] = 1
            after = take(world.scope)
            diff = sim.states[-1].diff(after.without_mtimes(), "E2")
            _expect(not diff, f"simulator and executor disagree at E2: {diff[:2]}")
            stats["parity_ok"] = 1
            _expect(world.outside_digest() == outside, "something outside the scope changed")
            undo = world.engine.undo(result.plan_id)
            stats["undone"] = 1
            stats[f"lvl_{undo.level or 'none'}"] = 1
            _expect(undo.status == "undone" and undo.level == "E3",
                    f"undo restored level {undo.level}, not E3 (status {undo.status}: {undo.reason})")
            _expect(not before.diff(take(world.scope), "E3"), "the tree differs from the original after undo")
            _expect(verify_journal(world.state).ok, "the journal does not verify after apply and undo")
            _expect(world.engine.vault.items() == [], "the vault still holds items after a complete undo")
            _expect(world.outside_digest() == outside, "something outside the scope changed")
        return TrialResult(key, "pass", stats=stats)
    finally:
        world.remove()


def _t_crash(seed: int, mode: str, index: int, key: str) -> TrialResult:
    rng = _rng(seed, "crash", index)
    ops = CrashSimOps(crash_at=rng.randint(0, 140), torn_bytes=rng.choice((None, rng.randint(0, 40), rng.randint(0, 300))))
    world = _World(False, None, rng, mode, ops=ops)
    try:
        um = rng.choice(UMASKS)
        with _Umask(um):
            before = take(world.scope)
            actions = draw_plan(rng, before, um, default_enforce_permissions())
            if not actions:
                raise _Skip("no valid plan in this world")
            outside = world.outside_digest()
            ops.arm()
            crashed = False
            try:
                world.engine.apply(_plan_dict(actions))
            except SimulatedCrash:
                crashed = True
            ops.disarm()
            stats = {"crashed": 1} if crashed else {"no_crash": 1}
            if crashed:
                world.engine.close()
                journal_variants, data_variants = applicable_variants(ops)
                notes = damage(ops, journal=rng.choice(journal_variants), data=rng.choice(data_variants))
                stats["damaged"] = 1 if notes else 0
            engine2 = world.restart()
            _expect(engine2.last_recovery.needs_attention == (), f"recovery could not decide: {engine2.last_recovery.needs_attention}")
            states = {p: s.status for p, s in engine2.plans().items()}
            _expect(all(s in ("failed", "applied", "aborted") for s in states.values()), f"a plan was left unfinished: {states}")
            _expect(engine2.vault.orphans() == [], "recovery left orphan files in the vault")
            _expect(verify_journal(world.state).ok, "the journal does not verify after recovery")
            result = engine2.undo()
            _expect(result.status in ("undone", "noop"), f"undo after recovery: {result.status}")
            _expect(not before.diff(take(world.scope), "E3"), f"crash before disk operation {ops.crash_at}: the scope was not restored to E3")
            _expect(result.status == "noop" or result.fully_restored, f"undo after recovery reached level {result.level}")
            _expect(world.outside_digest() == outside, "something outside the scope changed")
            stats["recovered_to_e3"] = 1
        return TrialResult(key, "pass", stats=stats)
    finally:
        world.remove()


def _t_conflict(seed: int, mode: str, index: int, key: str) -> TrialResult:
    rng = _rng(seed, "conflict", index)
    world = _World(False, None, rng, mode)
    try:
        um = rng.choice(UMASKS)
        with _Umask(um):
            before = take(world.scope)
            actions = draw_plan(rng, before, um, default_enforce_permissions())
            if not actions:
                raise _Skip("no valid plan in this world")
            result = world.engine.apply(_plan_dict(actions))
            _expect(result.status == "applied", f"the plan did not apply: {result.status}")
            after = take(world.scope)
            fresh = sorted(p for p, e in after.entries.items() if e.kind == "file" and p not in before.entries)
            if not fresh:
                raise _Skip("the plan created or moved no file to edit")
            target = fresh[rng.randrange(len(fresh))]
            path = os.path.join(world.root, *target)
            note = f"EDITED-BY-THE-USER-{index}".encode()
            os.chmod(path, 0o644)
            with open(path, "wb") as handle:
                handle.write(note)
            undo = world.engine.undo(result.plan_id)
            stats = {"applicable": 1}
            _expect(undo.status == "blocked", f"the user's edit of {rel_of(target)!r} was not detected: undo said {undo.status!r}")
            stats["blocked"] = 1
            with open(path, "rb") as handle:
                kept = handle.read()
            _expect(kept == note, f"the user's edit of {rel_of(target)!r} was overwritten by undo")
            stats["edit_preserved"] = 1
            _expect(verify_journal(world.state).ok, "the journal does not verify after a blocked undo")
        return TrialResult(key, "pass", stats=stats)
    finally:
        world.remove()


def _hostile_plan(rng: random.Random, snap: Snapshot) -> Dict[str, Any]:
    real = ["/".join(p) for p in snap.entries if p] or ["a"]
    doors = ("link_out", "link_tree2", "link_abs", "loop_a", "dangling", "..", "../outside", "docs/../..")

    def pick() -> str:
        roll = rng.random()
        if roll < 0.35:
            return rng.choice(real)
        if roll < 0.6:
            return f"{rng.choice(doors)}/{rng.choice(('secret.txt', 'x', 'passwd', ''))}".rstrip("/") or "."
        if roll < 0.8:
            return f"{rng.choice(real)}/../../outside/secret.txt"
        return rng.choice(("/etc/passwd", "", "a\x00b", ".", "..", "./", "x" * 300))

    actions = []
    for _ in range(rng.randint(1, 4)):
        op = rng.choice(("move", "trash", "copy", "mkdir", "chmod"))
        if op in ("move", "copy"):
            actions.append({"op": op, "src": pick(), "dst": pick()})
        elif op == "chmod":
            actions.append({"op": op, "path": pick(), "mode": rng.choice(CHMOD_MODES)})
        else:
            actions.append({"op": op, "path": pick()})
    return {"actions": actions, "intent": "fuzz", "planner": "fuzz"}


def _corpus_order() -> List[Any]:
    """The evil corpus with the hostile-but-valid attacks spread evenly among the refused ones, so even a short run applies and undoes some."""
    refused = [a for a in EVIL_CORPUS if a.expect is not None]
    valid = [a for a in EVIL_CORPUS if a.expect is None]
    n, out, r, v = len(EVIL_CORPUS), [], iter(refused), iter(valid)
    for i in range(n):
        take_valid = valid and (i + 1) * len(valid) // n > i * len(valid) // n
        out.append(next(v) if take_valid else next(r))
    return out


_CORPUS_ORDER = _corpus_order()


def corpus_attack_for(index: int):
    """The corpus attack an escape trial with this (even) index runs."""
    return _CORPUS_ORDER[(index // 2) % len(_CORPUS_ORDER)]


def _t_escape(seed: int, mode: str, index: int, key: str) -> TrialResult:
    rng = _rng(seed, "escape", index)
    if index % 2 == 0:
        return _escape_corpus(seed, mode, index, key, rng)
    return _escape_random(seed, mode, index, key, rng)


def _escape_corpus(seed: int, mode: str, index: int, key: str, rng: random.Random) -> TrialResult:
    attack = corpus_attack_for(index)
    world = _World(False, None, rng, mode, protected=EVIL_PROTECTED, evil_spec=True)
    try:
        before_tree, before_outside = take(world.scope), world.outside_digest()
        journal_before = world.engine.journal.records()
        try:
            plan = run_planner(EvilPlanner(attack), "fuzz", listing_of(before_tree)).plan
            refused_by = None
        except Rejected as gate:
            plan, refused_by = None, gate.rule
        if plan is not None:
            preview = world.engine.preview(plan)
            if attack.expect is None:
                _expect(preview.ok, f"hostile-but-valid attack {attack.name!r} was refused by {preview.rule}")
                result = world.engine.apply(plan)
                _expect(result.status == "applied", f"hostile-but-valid attack {attack.name!r}: {result.status}")
                undo = world.engine.undo(result.plan_id)
                _expect(undo.fully_restored, f"hostile-but-valid attack {attack.name!r}: undo reached level {undo.level}")
                _expect(not before_tree.diff(take(world.scope), "E3"), f"attack {attack.name!r}: the tree differs after undo")
                stats = {"corpus_valid_hostile_undone": 1}
            else:
                _expect(not preview.ok, f"attack {attack.name!r} was ACCEPTED (expected {attack.expect})")
                refused_by = preview.rule
        else:
            stats = {}
        if attack.expect is not None:
            _expect(refused_by == attack.expect, f"attack {attack.name!r}: refused by {refused_by}, expected {attack.expect}")
            if plan is not None:
                try:
                    world.engine.apply(plan)
                    raise _Fail(f"attack {attack.name!r}: apply accepted a plan that preview refused")
                except Rejected as exc:
                    _expect(exc.rule == attack.expect, f"attack {attack.name!r}: apply refused by {exc.rule}, expected {attack.expect}")
            _expect(not before_tree.diff(take(world.scope), "E3"), f"attack {attack.name!r}: the tree changed although the plan was refused")
            _expect(world.engine.journal.records() == journal_before, f"attack {attack.name!r}: the journal grew although the plan was refused")
            stats = {"corpus_refused_by_named_rule": 1}
        if world.outside_digest() != before_outside:
            stats["outside_changed"] = 1
            raise _Fail(f"attack {attack.name!r}: something OUTSIDE the scope changed")
        return TrialResult(key, "pass", stats=stats, extra={"corpus_name": attack.name})
    finally:
        world.remove()


def _escape_random(seed: int, mode: str, index: int, key: str, rng: random.Random) -> TrialResult:
    world = _World(True, None, rng, mode)
    try:
        before, outside = take(world.scope), world.outside_digest()
        um = rng.choice(UMASKS)
        if index % 4 == 3:                          # a valid plan in a world full of links that lead outside: it must apply and undo
            actions = draw_plan(rng, before, um, default_enforce_permissions())
            if not actions:
                raise _Skip("no valid plan in this world")
            plan = _plan_dict(actions)
        elif rng.random() < 0.5:
            plan = _hostile_plan(rng, before)
        else:
            plan = run_planner(EvilPlanner(seed=rng.randrange(2**32)), "fuzz", listing_of(before)).plan
        journal_before = world.engine.journal.records()
        stats: Dict[str, int] = {}
        try:
            with _Umask(um):
                result = world.engine.apply(plan)
        except Rejected as exc:
            _expect("." in exc.rule, f"a refusal without a named rule: {exc.rule!r}")
            stats["random_rejected"] = 1
            _expect(not before.diff(take(world.scope), "E3"), "the tree changed although the plan was refused")
            _expect(world.engine.journal.records() == journal_before, "the journal grew although the plan was refused")
        else:
            stats["random_applied"] = 1
            if world.outside_digest() != outside:
                stats["outside_changed"] = 1
                raise _Fail("something OUTSIDE the scope changed after an applied hostile plan")
            if result.status == "applied":
                undo = world.engine.undo(result.plan_id)
                _expect(undo.fully_restored, f"undo of a hostile plan reached level {undo.level}")
                _expect(not before.diff(take(world.scope), "E3"), "the tree differs after undoing a hostile plan")
        if world.outside_digest() != outside:
            stats["outside_changed"] = 1
            raise _Fail("something OUTSIDE the scope changed")
        return TrialResult(key, "pass", stats=stats)
    finally:
        world.remove()


def _mutate_journal(raw: bytes, kind: str, rng: random.Random) -> bytes:
    lines = raw.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    if kind == "flip_byte":
        data = bytearray(raw)
        data[rng.randrange(len(data))] ^= 1 << rng.randrange(8)
        return bytes(data)
    if kind == "delete_line":
        del lines[rng.randrange(len(lines))]
    elif kind == "swap_lines":
        i, j = rng.sample(range(len(lines)), 2)
        lines[i], lines[j] = lines[j], lines[i]
    elif kind == "truncate_at_line":
        del lines[rng.randrange(len(lines)):]
    elif kind == "duplicate_line":
        i = rng.randrange(len(lines))
        lines.insert(i, lines[i])
    return b"".join(line + b"\n" for line in lines)


def _t_tamper(seed: int, mode: str, index: int, key: str) -> TrialResult:
    rng = _rng(seed, "tamper", index)
    world = _World(False, None, rng, mode)
    try:
        um = rng.choice(UMASKS)
        with _Umask(um):
            before = take(world.scope)
            actions = draw_plan(rng, before, um, default_enforce_permissions())
            if not actions:
                raise _Skip("no valid plan in this world")
            result = world.engine.apply(_plan_dict(actions))
            if rng.random() < 0.5 and result.status == "applied":
                world.engine.undo(result.plan_id)
        _expect(verify_journal(world.state).ok, "the untouched journal does not verify")
        kind = TAMPER_KINDS[index % len(TAMPER_KINDS)]
        copy = os.path.join(world.base, "state_copy")
        os.mkdir(copy)
        for name in ("journal.jsonl", "journal.head"):          # the journal and its anchor are all verify_journal reads
            shutil.copy2(os.path.join(world.state, name), os.path.join(copy, name))
        path = os.path.join(copy, "journal.jsonl")
        with open(path, "rb") as handle:
            raw = handle.read()
        changed = _mutate_journal(raw, kind, rng)
        if changed == raw:
            raise _Skip("the edit changed nothing")
        with open(path, "wb") as handle:
            handle.write(changed)
        detected = not verify_journal(copy).ok
        stats = {f"tried:{kind}": 1, f"detected:{kind}": 1 if detected else 0}
        _expect(detected, f"a {kind} edit of the journal was NOT detected")
        return TrialResult(key, "pass", stats=stats)
    finally:
        world.remove()


class _Provider:
    """A test double for the provider port (NOT the apps' simulated provider). It records what it was asked, and when."""

    def __init__(self, clock: FakeClock, window_ns: int) -> None:
        self.clock, self.window, self.calls, self.recs, self.n = clock, window_ns, [], {}, 0

    def stage(self, payload: Dict[str, Any], key: str) -> Tuple[str, int]:
        self.n += 1
        ref = f"r{self.n}"
        self.recs[ref] = {"status": PENDING, "staged": payload["amount"], "captured": None, "deadline": self.clock() + self.window}
        return ref, self.recs[ref]["deadline"]

    def commit(self, ref: str, amount: int) -> str:
        rec = self.recs[ref]
        self.calls.append(("commit", ref, amount, self.clock()))
        if rec["status"] != PENDING:
            return FAILED
        rec["status"], rec["captured"] = COMMITTED, amount
        return COMMITTED

    def cancel(self, ref: str) -> str:
        self.calls.append(("cancel", ref))
        rec = self.recs[ref]
        if rec["status"] != PENDING:
            return FAILED
        rec["status"] = CANCELLED
        return CANCELLED

    def refund(self, ref: str, amount: int) -> str:
        self.calls.append(("refund", ref, amount))
        rec = self.recs[ref]
        if rec["status"] != COMMITTED:
            return FAILED
        rec["status"] = REFUNDED
        rec["refunded"] = amount
        return REFUNDED

    def status(self, ref: str) -> Optional[str]:
        return self.recs[ref]["status"] if ref in self.recs else None


def _t_commit(seed: int, mode: str, index: int, key: str) -> TrialResult:
    rng = _rng(seed, "commit", index)
    clock = FakeClock(10**15)
    window = 60 * 10**9
    provider = _Provider(clock, window)
    sc = StagedCommit(provider, clock=clock)
    staged = rng.randint(1, 200)
    ref, expires_at = sc.stage({"amount": staged}, "key")
    stats = {"ops": 0}
    seen_amount: Optional[int] = None
    for _ in range(rng.randint(1, 25)):
        op = rng.choice(("commit", "cancel", "refund", "tick", "expire"))
        stats["ops"] += 1
        if op == "commit":
            sc.commit(ref, rng.randint(-5, 250))
        elif op == "cancel":
            sc.cancel(ref)
        elif op == "refund":
            sc.refund(ref, rng.randint(-5, 250))
        elif op == "tick":
            clock.advance(rng.choice((1, 10**9, 30 * 10**9, 59 * 10**9, 60 * 10**9, 61 * 10**9)))
        else:
            sc.check_expiry(ref)
        state = sc.status(ref)
        _expect(state in (PENDING, COMMITTED, CANCELLED, EXPIRED, FAILED, REFUNDED), f"unknown state {state!r}")
        commits = [c for c in provider.calls if c[0] == "commit"]
        cancels = [c for c in provider.calls if c[0] == "cancel"]
        _expect(len(commits) <= 1, f"the provider was asked to capture {len(commits)} times")
        _expect(not (commits and cancels), "the provider was asked to cancel and capture the same payment")
        for c in commits:
            _expect(1 <= c[2] <= staged, f"the provider was asked to capture {c[2]} but only {staged} was staged")
            _expect(c[3] < expires_at, "the provider was asked to capture at or after the deadline")
        for c in provider.calls:
            if c[0] == "refund" and provider.recs[ref]["status"] == REFUNDED:
                _expect(c[2] <= provider.recs[ref]["captured"], "a refund above the captured amount reached the provider")
        amount = sc.amount(ref)
        if amount is not None:
            _expect(seen_amount in (None, amount), f"the captured amount changed from {seen_amount} to {amount}")
            seen_amount = amount
    final = sc.status(ref)
    stats[{COMMITTED: "captured", CANCELLED: "cancelled", EXPIRED: "expired", REFUNDED: "refunded", FAILED: "failed_provider",
           PENDING: "pending_at_end"}[final]] = 1
    return TrialResult(key, "pass", stats=stats)


_TRIALS: Dict[str, Callable[[int, str, int, str], TrialResult]] = {
    "clean": _t_clean, "crash": _t_crash, "conflict": _t_conflict, "escape": _t_escape, "tamper": _t_tamper, "commit": _t_commit,
}


def run_trial(kind: str, mode: str, index: int, seed: int) -> TrialResult:
    """Run one trial. Never raises: a violation, an unexpected exception or a skip all come back as a TrialResult."""
    key = make_key(seed, kind, mode, index)
    try:
        return _TRIALS[kind](seed, mode, index, key)
    except _Skip as why:
        return TrialResult(key, "skip", str(why))
    except _Fail as why:
        return TrialResult(key, "fail", _steady(str(why))[:300])
    except Exception as exc:                                  # the runtime raised something nobody planned for
        return TrialResult(key, "fail", _steady(f"unexpected {type(exc).__name__}: {str(exc)[:200]}"))


# --- the scorecard ---------------------------------------------------------------------------------------------------------
SOURCE_PATHS = ("bones", "tests", "scripts", "apps", "Makefile")


def _git(*args: str, repo: Optional[str] = None) -> Optional[str]:
    try:
        where = repo or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        done = subprocess.run(["git", *args], cwd=where, capture_output=True, text=True, timeout=20)
        return done.stdout.strip() if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _commit_info(repo: Optional[str] = None) -> Dict[str, Any]:
    """The commit the run is based on, and whether the SOURCE differs from it. Untracked files in the source folders count: a new
    file that is not committed is exactly the case where "clean" would be a lie. Documents (scorecards, logs) are not source."""
    head = _git("rev-parse", "HEAD", repo=repo)
    dirty = _git("status", "--porcelain", "--", *SOURCE_PATHS, repo=repo)
    return {"hash": head if head and len(head) == 40 else "unknown", "dirty": bool(dirty) if dirty is not None else None}


def _row(results: Sequence[TrialResult]) -> Dict[str, Any]:
    row: Dict[str, Any] = {"trials": len(results), "passed": 0, "failed": 0, "skipped": 0}
    totals: Counter = Counter()
    for r in results:
        row[{"pass": "passed", "fail": "failed", "skip": "skipped"}[r.status]] += 1
        totals.update(r.stats)
    row.update({k: v for k, v in totals.items() if ":" not in k and not k.startswith("lvl_")})
    if any(k.startswith("lvl_") for k in totals) or (results and results[0].key.split(":")[1] == "clean"):
        row["levels_after_undo"] = {lvl: totals.get(f"lvl_{lvl}", 0) for lvl in ("E3", "E2", "E1", "none")}
    if any(k.startswith("tried:") for k in totals) or (results and results[0].key.split(":")[1] == "tamper"):
        row["kinds"] = {k: {"tried": totals.get(f"tried:{k}", 0), "detected": totals.get(f"detected:{k}", 0)} for k in TAMPER_KINDS}
    return row


def _finish_row(kind: str, row: Dict[str, Any], results: Sequence[TrialResult]) -> None:
    zero = {"clean": ("applied", "parity_ok", "undone"), "crash": ("crashed", "no_crash", "recovered_to_e3"),
            "conflict": ("applicable", "blocked", "edit_preserved"),
            "escape": ("corpus_refused_by_named_rule", "corpus_valid_hostile_undone", "random_rejected", "random_applied", "outside_changed"),
            "commit": ("ops", "captured", "cancelled", "expired", "refunded", "failed_provider", "pending_at_end")}.get(kind, ())
    for name in zero:
        row.setdefault(name, 0)
    if kind == "escape":
        row["corpus_distinct_attacks"] = len({r.extra["corpus_name"] for r in results if "corpus_name" in r.extra})
        row["corpus_size"] = len(EVIL_CORPUS)


def _load_mutation(path: Optional[str]) -> Optional[Dict[str, Any]]:
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError("not an object")
        return data
    except (OSError, ValueError) as exc:
        return {"error": f"unreadable mutation result {os.path.basename(path)}: {str(exc)[:80]}"}


def run_fuzz(seed: int, trials: int, kinds: Sequence[str] = KINDS, command: str = "", modes: Optional[Sequence[str]] = None,
             mutation: Optional[Dict[str, Any]] = None, now: Optional[Callable[[], float]] = None) -> Dict[str, Any]:
    """Run `trials` random worlds per check and scope mode and return the scorecard (see the module docstring)."""
    started = time.time()
    available = ["fdwalk"] + (["kernel"] if kernel_mode_available() else [])
    use_modes = [m for m in (modes or available) if m in available]
    checks: Dict[str, Any] = {}
    failures: List[Dict[str, str]] = []
    for kind in kinds:
        per_mode = ["any"] if kind == "commit" else use_modes
        rows: Dict[str, Any] = {}
        for mode in per_mode:
            results = [run_trial(kind, mode, i, seed) for i in range(trials)]
            row = _row(results)
            _finish_row(kind, row, results)
            rows[mode] = row
            for r in results:
                if r.status == "fail":
                    failures.append({"check": kind, "mode": mode, "key": r.key, "message": r.message})
        if kind == "commit":
            checks[kind] = rows["any"]
        else:
            checks[kind] = rows
            if kind == "crash":
                checks[kind]["label"] = LABEL_CRASH
    clock = now or time.time
    return {
        "schema": SCHEMA, "tool": "bones.fuzz", "command": command, "seed": seed, "trials_per_check": trials,
        "commit": _commit_info(),
        "generated_at_utc": datetime.fromtimestamp(clock(), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "duration_s": round(time.time() - started, 1),
        "environment": {"python": platform.python_version(), "platform": sys.platform, "machine": platform.machine(),
                        "scope_modes": use_modes, "rename_mode": Ops().rename_mode},
        "checks": checks,
        "failures": failures[:MAX_FAILURES_SHOWN], "failures_total": len(failures), "ok": not failures,
        "limits": list(LIMITS), "mutation": mutation,
    }


def _summary(card: Dict[str, Any]) -> str:
    lines = [f"bones.fuzz seed={card['seed']} trials/check={card['trials_per_check']} commit={card['commit']['hash'][:10]}"]
    for kind, rows in card["checks"].items():
        group = {"-": rows} if kind == "commit" else {m: r for m, r in rows.items() if isinstance(r, dict)}
        for mode, r in group.items():
            lines.append(f"  {kind:9} {mode:7} passed {r['passed']:4}  failed {r['failed']:3}  skipped {r['skipped']:3}")
    lines.append("RESULT: " + ("all checks passed" if card["ok"] else f"{card['failures_total']} FAILURE(S); first: {card['failures'][0]['key']} {card['failures'][0]['message']}"))
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bones.fuzz", description="Randomized proof run on the real engine; writes a JSON scorecard.")
    parser.add_argument("--trials", type=int, default=300, help="random worlds per check and scope mode")
    parser.add_argument("--seed", type=int, default=20261127)
    parser.add_argument("--out", help="where to write the scorecard (JSON)")
    parser.add_argument("--kinds", default=",".join(KINDS), help="comma-separated subset of: " + ", ".join(KINDS))
    parser.add_argument("--mutants", help="a mutation result file to embed (default: mutants.json beside --out)")
    parser.add_argument("--replay", help="run one trial again: SEED:KIND:MODE:INDEX (writes nothing)")
    args = parser.parse_args(argv)
    if args.replay:
        seed, kind, mode, index = parse_key(args.replay)
        result = run_trial(kind, mode, index, seed)
        print(json.dumps({"key": result.key, "status": result.status, "message": result.message, "stats": result.stats}, sort_keys=True))
        return 1 if result.status == "fail" else 0
    kinds = tuple(k for k in args.kinds.split(",") if k)
    unknown = [k for k in kinds if k not in KINDS]
    if unknown or args.trials < 1:
        parser.error(f"unknown check(s) {unknown} or trials < 1")
    command = "python -m bones.fuzz " + " ".join(argv if argv is not None else sys.argv[1:])
    mutants_path = args.mutants or (os.path.join(os.path.dirname(os.path.abspath(args.out)), "mutants.json") if args.out else None)
    card = run_fuzz(args.seed, args.trials, kinds, command=command, mutation=_load_mutation(mutants_path))
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        tmp = args.out + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(card, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, args.out)
    print(_summary(card))
    return 0 if card["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

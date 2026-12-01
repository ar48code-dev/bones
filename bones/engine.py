"""The engine (R4-R9, R14, R29): validate -> simulate -> journal intent -> apply -> journal done; undo last-in-first-out.

Protocol, journal vocabulary and plan states: .kiro/specs/bones-runtime/design.md, "Journal record kinds and the engine's
protocol". Short version of one step: (1) re-resolve and read the pre-state, (2) append `intent` with everything needed to
reverse the step (fsync), (3) perform the effect through `ioops.Ops`, (4) append `done`. Undo walks the plan's done steps
last to first; before reversing a step it checks that the object still matches what the plan left (an E2 signature:
content, mode and structure, never modification times). A mismatch is a conflict (R8): the user's change is preserved,
the undo stops, and the conflict is journaled. After every undo the whole scope is re-read and compared with the stored
pre-plan snapshot; the level actually achieved (E3, E2, E1 or none) is reported with the reason when it is below E3.

Not here yet (later tasks): recovery of an unfinished step after a crash (T7), automatic rollback of a failed plan (T8).
A step that fails during execution is journaled as `step_failed`; the plan can then be undone like any other.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from .actions import Action, Chmod, Copy, Mkdir, Move, Plan, Trash, validate_plan
from .errors import Conflict, Rejected
from .fsstate import Snapshot, read_at, signature, snapshot_from_bytes, snapshot_to_bytes, take
from .ioops import Ops
from .journal import Journal, Record, canonical
from .scope import Scope
from .simulate import default_enforce_permissions, simulate_plan
from .vault import Vault

_ID = re.compile(r"[0-9a-f]{8,64}")
Parts = tuple[str, ...]


def _rel(parts: Parts) -> str:
    return "/".join(parts) if parts else "."


def _parts(rel: str) -> Parts:
    return () if rel == "." else tuple(rel.split("/"))


def _current_umask() -> int:
    old = os.umask(0)
    os.umask(old)
    return old


# --- results -----------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Preview:
    ok: bool
    risk_badge: str | None = None
    controls: tuple[str, ...] = ()
    vault_bytes: int = 0
    failed_step: int | None = None
    rule: str | None = None
    message: str = ""


@dataclass(frozen=True)
class ApplyResult:
    plan_id: str
    status: str                  # "applied" or "failed"
    steps_done: int
    failed_step: int | None = None
    error: str | None = None


@dataclass(frozen=True)
class StepOutcome:
    step: int
    op: str
    result: str                  # "undone" or "conflict"
    detail: str = ""


@dataclass(frozen=True)
class UndoResult:
    plan_id: str | None
    status: str                  # "undone", "blocked" or "noop"
    steps: tuple[StepOutcome, ...] = ()
    level: str | None = None     # E3, E2, E1 or None, from re-reading the whole scope
    reason: str | None = None    # why the level is below E3
    differences: tuple[str, ...] = ()
    message: str = ""

    @property
    def changed(self) -> bool:
        return self.status != "noop"

    @property
    def fully_restored(self) -> bool:
        """True only when every step was reversed AND the whole scope verified at E3 (R9)."""
        return self.status == "undone" and self.level == "E3"


# --- replaying the journal ------------------------------------------------------------------------------------------------

@dataclass
class StepState:
    intent: Record | None = None
    done: Record | None = None
    failed: bool = False
    undone: bool = False


@dataclass
class PlanState:
    plan_id: str
    begin: Record
    steps: dict[int, StepState] = field(default_factory=dict)
    ended: bool = False
    failed: bool = False
    aborted: bool = False
    undo_open: bool = False
    undo_final: str | None = None

    @property
    def status(self) -> str:
        if self.aborted:
            return "aborted"
        if self.undo_open:
            return "undoing"
        if self.undo_final is not None:
            return self.undo_final            # "undone" or "blocked"
        if self.ended:
            return "applied"
        if self.failed:
            return "failed"
        return "open"


def replay(records: tuple[Record, ...] | list[Record]) -> dict[str, PlanState]:
    plans: dict[str, PlanState] = {}
    for rec in records:
        pid = rec.data.get("plan_id")
        if rec.kind == "plan_begin":
            plans[pid] = PlanState(pid, rec)
            continue
        plan = plans.get(pid)
        if plan is None:
            continue
        step = rec.data.get("step")
        if rec.kind == "intent":
            plan.steps.setdefault(step, StepState()).intent = rec
        elif rec.kind == "done":
            plan.steps.setdefault(step, StepState()).done = rec
        elif rec.kind == "step_failed":
            plan.steps.setdefault(step, StepState()).failed = True
            plan.failed = True
        elif rec.kind == "plan_end":
            plan.ended = True
        elif rec.kind == "plan_aborted":
            plan.aborted = True
        elif rec.kind == "undo_begin":
            plan.undo_open, plan.undo_final = True, None
        elif rec.kind == "undone":
            plan.steps.setdefault(step, StepState()).undone = True
        elif rec.kind == "undo_end":
            plan.undo_open, plan.undo_final = False, rec.data.get("status")
    return plans


# --- the engine --------------------------------------------------------------------------------------------------------------

class Engine:
    def __init__(self, scope: Scope, state_dir: str, *, ops: Ops | None = None, clock: Callable[[], int] = time.time_ns,
                 ids: Callable[[], str] | None = None, vault_max_bytes: int | None = None, vault_retention_ns: int | None = None,
                 enforce_permissions: bool | None = None) -> None:
        self.scope = scope
        self.state_dir = os.path.abspath(state_dir)
        self._check_state_dir_is_outside_the_scope()
        self.ops = ops or Ops()
        self.clock = clock
        self.ids = ids or (lambda: uuid.uuid4().hex)
        self.enforce = default_enforce_permissions() if enforce_permissions is None else enforce_permissions
        self.journal = Journal(self.state_dir, scope_mode=scope.mode, rename_mode=self.ops.rename_mode, ops=self.ops, clock=clock)
        self.vault = Vault(os.path.join(self.state_dir, "vault"), ops=self.ops, max_bytes=vault_max_bytes,
                           retention_ns=vault_retention_ns, clock=clock)
        self.snapshot_dir = os.path.join(self.state_dir, "snapshots")

    def close(self) -> None:
        self.journal.close()

    def _check_state_dir_is_outside_the_scope(self) -> None:
        state = [c for c in os.path.realpath(self.state_dir).split("/") if c]
        root = [c for c in self.scope.root_path.split("/") if c]
        n = min(len(state), len(root))
        if state[:n] == root[:n]:  # one contains the other (or they are equal); component-wise, never a string prefix
            raise Rejected("R2.state_inside_scope", "the state directory (journal, vault) must be outside the scope, and the scope outside it")

    # --- reading state -----------------------------------------------------------------------------------------------
    def plans(self) -> dict[str, PlanState]:
        return replay(self.journal.records())

    def _open_dir(self, parts: Parts) -> int:
        fd = os.dup(self.scope.root_fd)
        try:
            for part in parts:
                nxt = self.ops.open_dir_at(fd, part)
                os.close(fd)
                fd = nxt
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _object(self, parts: Parts) -> dict[tuple[str, ...], Any] | None:
        """Entries of the object at `parts` (relative keys), or None if it is absent."""
        if not parts:
            raise ValueError("the scope root is not an object a plan can touch")
        parent = self._open_dir(parts[:-1])
        try:
            return read_at(parent, parts[-1])
        finally:
            os.close(parent)

    def _sig_at(self, parts: Parts) -> str | None:
        entries = self._object(parts)
        return None if entries is None else signature(entries)

    # --- preview and apply -------------------------------------------------------------------------------------------
    def _vault_bytes(self, snap: Snapshot, plan: Plan, states: tuple[Snapshot, ...]) -> int:
        total = 0
        for i, action in enumerate(plan.actions):
            if isinstance(action, Trash):
                before = snap if i == 0 else states[i - 1]
                where = before.resolve(action.path, self.enforce).parts
                total += sum(e.size or 0 for p, e in before.entries.items() if p[: len(where)] == where and e.kind == "file")
        return total

    def preview(self, plan_dict: Any) -> Preview:
        """Validate and simulate; touches nothing and writes nothing."""
        try:
            plan, snap, sim = self._validate_and_simulate(plan_dict)
        except Rejected as exc:
            return Preview(False, failed_step=exc.step, rule=exc.rule, message=exc.message)
        vault_bytes = self._vault_bytes(snap, plan, sim.states)
        return Preview(True, plan.risk_badge.value, tuple(c.value for c in plan.controls), vault_bytes)

    def _validate_and_simulate(self, plan_dict: Any):
        plan = validate_plan(plan_dict)
        snap = take(self.scope)
        sim = simulate_plan(snap, plan, umask=_current_umask(), enforce_permissions=self.enforce)
        if not sim.ok:
            bad = sim.steps[sim.failed_step]
            raise Rejected(bad.rule or "R3.rejected", bad.message, step=sim.failed_step)
        return plan, snap, sim

    def _unfinished(self) -> PlanState | None:
        for state in self.plans().values():
            if state.status in ("open", "undoing"):
                return state
        return None

    def apply(self, plan_dict: Any, *, plan_id: str | None = None) -> ApplyResult:
        """Run a plan. Rejected (nothing changed, nothing journaled) if it fails validation, simulation or the vault capacity
        check. Otherwise returns "applied", or "failed" with the failing step (earlier steps stay done; see undo)."""
        unfinished = self._unfinished()
        if unfinished is not None:
            raise Conflict(f"plan {unfinished.plan_id} is unfinished ({unfinished.status}); recover or finish it first")
        plan, snap, sim = self._validate_and_simulate(plan_dict)
        vault_bytes = self._vault_bytes(snap, plan, sim.states)
        self.vault.check_capacity(vault_bytes)                      # R12: before anything changes
        plan_id = self.ids() if plan_id is None else plan_id
        if not (isinstance(plan_id, str) and _ID.fullmatch(plan_id)):
            raise Rejected("R1.bad_plan_id", "a plan id is 8 to 64 lowercase hex characters")

        pre = snapshot_to_bytes(snap)
        self.ops.makedirs(self.snapshot_dir)
        self.ops.write_atomic(os.path.join(self.snapshot_dir, f"{plan_id}.pre.json"), pre)   # durable BEFORE plan_begin
        meta = plan_dict if isinstance(plan_dict, dict) else {}
        self.journal.append("plan_begin", {
            "plan_id": plan_id, "intent": str(meta.get("intent") or ""), "planner": str(meta.get("planner") or ""),
            "steps": len(plan.actions), "plan_sha256": hashlib.sha256(canonical(plan.to_dict())).hexdigest(),
            "pre_snapshot": {"file": f"{plan_id}.pre.json", "sha256": hashlib.sha256(pre).hexdigest(), "entries": len(snap)},
            "vault_bytes": vault_bytes, "umask": _current_umask(),
        })
        done = 0
        for index, action in enumerate(plan.actions):
            try:
                prepared = self._prepare(plan_id, index, action)
            except (OSError, Rejected, Conflict) as exc:
                return self._fail(plan_id, index, done, exc)
            self.journal.append("intent", prepared)                  # inverse information is durable before the effect
            try:
                post = self._effect(action, prepared)
            except (OSError, Rejected, Conflict) as exc:
                return self._fail(plan_id, index, done, exc)
            self.journal.append("done", {"plan_id": plan_id, "step": index, "post": post})
            done += 1
        self.journal.append("plan_end", {"plan_id": plan_id, "steps_done": done})
        return ApplyResult(plan_id, "applied", done)

    def _fail(self, plan_id: str, step: int, done: int, exc: BaseException) -> ApplyResult:
        text = (exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc))[:300]
        self.journal.append("step_failed", {"plan_id": plan_id, "step": step, "error": text})
        return ApplyResult(plan_id, "failed", done, failed_step=step, error=text)

    # --- one step: prepare (read the pre-state, collect inverse info), effect ---------------------------------------------
    def _touched(self, dirs: list[Parts]) -> dict[str, int]:
        out: dict[str, int] = {}
        for parts in dirs:
            fd = self._open_dir(parts)
            try:
                out[_rel(parts)] = os.fstat(fd).st_mtime_ns
            finally:
                os.close(fd)
        return out

    def _prepare(self, plan_id: str, step: int, action: Action) -> dict[str, Any]:
        data: dict[str, Any] = {"plan_id": plan_id, "step": step, "op": action.op, "action": action.to_dict()}
        if isinstance(action, Mkdir):
            target = self.scope.resolve(action.path).parts
            data.update(path=_rel(target), pre=None, touched_dirs=self._touched([target[:-1]]))
        elif isinstance(action, Move):
            src, dst = self.scope.resolve(action.src).parts, self.scope.resolve(action.dst).parts
            entries = self._object(src)
            touched = [src[:-1], dst[:-1]] + ([src] if entries is not None and entries[()].kind == "dir" else [])
            data.update(src=_rel(src), dst=_rel(dst), pre=None if entries is None else signature(entries),
                        touched_dirs=self._touched(list(dict.fromkeys(touched))))
        elif isinstance(action, Trash):
            target = self.scope.resolve(action.path).parts
            entries = self._object(target)
            data.update(path=_rel(target), pre=None if entries is None else signature(entries), vault_id=self.ids(),
                        touched_dirs=self._touched([target[:-1]]))
        elif isinstance(action, Copy):
            src, dst = self.scope.resolve(action.src).parts, self.scope.resolve(action.dst).parts
            entries = self._object(src)
            data.update(src=_rel(src), dst=_rel(dst), pre=None if entries is None else signature(entries),
                        touched_dirs=self._touched([dst[:-1]]))
        elif isinstance(action, Chmod):
            target = self.scope.resolve(action.path).parts
            parent = self._open_dir(target[:-1])
            try:
                st = self.ops.lstat_at(parent, target[-1])
            finally:
                os.close(parent)
            entries = self._object(target)
            data.update(path=_rel(target), pre=None if entries is None else signature(entries), old_mode=stat.S_IMODE(st.st_mode),
                        touched_dirs={})
        else:  # pragma: no cover - the schema is closed
            raise Rejected("R1.unknown_op", f"no executor for {action.op}")
        return data

    def _effect(self, action: Action, d: dict[str, Any]) -> str | None:
        """Perform the step and return its post signature (None when the object no longer exists)."""
        ops = self.ops
        if isinstance(action, Mkdir):
            parts = _parts(d["path"])
            parent = self._open_dir(parts[:-1])
            try:
                ops.mkdir_at(parent, parts[-1], 0o777)
                ops.fsync(parent)
            finally:
                os.close(parent)
            return self._sig_at(parts)
        if isinstance(action, Move):
            src, dst = _parts(d["src"]), _parts(d["dst"])
            sp, dp = self._open_dir(src[:-1]), self._open_dir(dst[:-1])
            try:
                ops.rename_noreplace(sp, src[-1], dp, dst[-1])
                ops.fsync(dp)
                ops.fsync(sp)
            finally:
                os.close(sp)
                os.close(dp)
            return self._sig_at(dst)
        if isinstance(action, Copy):
            src, dst = _parts(d["src"]), _parts(d["dst"])
            sp, dp = self._open_dir(src[:-1]), self._open_dir(dst[:-1])
            try:
                ops.copy_file_at(sp, src[-1], dp, dst[-1])
                ops.fsync(dp)
            finally:
                os.close(sp)
                os.close(dp)
            return self._sig_at(dst)
        if isinstance(action, Chmod):
            parts = _parts(d["path"])
            parent = self._open_dir(parts[:-1])
            try:
                if not stat.S_ISREG(ops.lstat_at(parent, parts[-1]).st_mode):
                    raise OSError(22, "not a regular file")
                ops.chmod_at(parent, parts[-1], action.mode_int)
                ops.fsync(parent)
            finally:
                os.close(parent)
            return self._sig_at(parts)
        if isinstance(action, Trash):
            parts = _parts(d["path"])
            parent = self._open_dir(parts[:-1])
            try:
                self.vault.stash(d["vault_id"], parent, parts[-1])           # the copy is complete and fsynced first
                ops.remove_tree_at(parent, parts[-1])
                ops.fsync(parent)
            finally:
                os.close(parent)
            return None
        raise Rejected("R1.unknown_op", f"no executor for {action.op}")  # pragma: no cover

    # --- undo ----------------------------------------------------------------------------------------------------------
    def undo(self, plan_id: str | None = None) -> UndoResult:
        states = self.plans()
        order = list(states)
        live = [pid for pid in order if states[pid].status not in ("undone", "aborted")]
        if plan_id is not None and plan_id not in states:
            raise Rejected("R29.unknown_plan", f"there is no plan {plan_id}")
        if plan_id is not None and states[plan_id].status in ("undone", "aborted"):
            return UndoResult(plan_id, "noop", message=f"plan {plan_id} is already {states[plan_id].status}; nothing was changed (R14)")
        if not live:
            if order:
                last = order[-1]
                return UndoResult(last, "noop", message=f"plan {last} is already {states[last].status}; nothing was changed (R14)")
            return UndoResult(None, "noop", message="there is nothing to undo; nothing was changed")
        latest = live[-1]
        if plan_id is not None and plan_id != latest:
            later = [pid for pid in live if order.index(pid) > order.index(plan_id)]
            raise Rejected("R29.not_latest", f"plan {plan_id} is not the most recent plan that can be undone; undo these first, latest first: "
                           + ", ".join(reversed(later)))
        state = states[latest]
        if state.status == "open":
            raise Conflict(f"plan {latest} was interrupted; recover before undoing")

        self.journal.append("undo_begin", {"plan_id": latest})
        outcomes: list[StepOutcome] = []
        blocked = False
        todo = sorted((i for i, s in state.steps.items() if s.done is not None and not s.undone), reverse=True)   # last to first
        for index in todo:
            step = state.steps[index]
            outcome = self._undo_step(state, index, step)
            outcomes.append(outcome)
            if outcome.result == "conflict":
                blocked = True
                break
            self.journal.append("undone", {"plan_id": latest, "step": index})
        level, reason, diffs = self._verify_after(state, blocked)
        status = "blocked" if blocked else "undone"
        self.journal.append("undo_end", {"plan_id": latest, "status": status, "level": level, "reason": reason, "differences": list(diffs)})
        return UndoResult(latest, status, tuple(outcomes), level, reason, diffs)

    def _undo_step(self, state: PlanState, index: int, step: StepState) -> StepOutcome:
        d = step.intent.data  # type: ignore[union-attr]
        op, post = d["op"], step.done.data["post"]  # type: ignore[union-attr]
        pid = state.plan_id

        def conflict(reason: str, found: str | None = None) -> StepOutcome:
            self.journal.append("conflict", {"plan_id": pid, "step": index, "reason": reason, "expected": post, "found": found})
            return StepOutcome(index, op, "conflict", reason)

        try:
            if op == "mkdir":
                parts = _parts(d["path"])
                found = self._sig_at(parts)
                if found != post:
                    return conflict("the folder changed since the plan (it is no longer the empty folder the plan made)", found)
                parent = self._open_dir(parts[:-1])
                try:
                    self.ops.rmdir_at(parent, parts[-1])
                finally:
                    os.close(parent)
            elif op == "move":
                src, dst = _parts(d["src"]), _parts(d["dst"])
                found = self._sig_at(dst)
                if found != post:
                    return conflict("the moved item changed since the plan", found)
                sp, dp = self._open_dir(src[:-1]), self._open_dir(dst[:-1])
                try:
                    self.ops.rename_noreplace(dp, dst[-1], sp, src[-1])
                    self.ops.fsync(sp)
                    self.ops.fsync(dp)
                except FileExistsError:
                    return conflict(f"the original path {d['src']!r} is occupied by something else; nothing was overwritten")
                finally:
                    os.close(sp)
                    os.close(dp)
            elif op == "copy":
                dst = _parts(d["dst"])
                found = self._sig_at(dst)
                if found != post:
                    return conflict("the copy changed since the plan", found)
                parent = self._open_dir(dst[:-1])
                try:
                    self.ops.remove_tree_at(parent, dst[-1])
                    self.ops.fsync(parent)
                finally:
                    os.close(parent)
            elif op == "chmod":
                parts = _parts(d["path"])
                found = self._sig_at(parts)
                if found != post:
                    return conflict("the file's mode or content changed since the plan", found)
                parent = self._open_dir(parts[:-1])
                try:
                    self.ops.chmod_at(parent, parts[-1], d["old_mode"])
                    self.ops.fsync(parent)
                finally:
                    os.close(parent)
            elif op == "trash":
                parts = _parts(d["path"])
                parent = self._open_dir(parts[:-1])
                try:
                    try:
                        self.ops.lstat_at(parent, parts[-1])
                        return conflict(f"the original path {d['path']!r} is occupied; the vault copy was kept")
                    except FileNotFoundError:
                        pass
                    try:
                        self.vault.restore(d["vault_id"], parent, parts[-1])
                    except Conflict as exc:
                        return conflict(str(exc))
                finally:
                    os.close(parent)
                self.vault.discard(d["vault_id"])
            else:  # pragma: no cover
                return conflict(f"unknown operation {op!r}")
        except (FileNotFoundError, NotADirectoryError) as exc:
            return conflict(f"the location no longer exists ({exc.strerror})")
        except OSError as exc:
            return conflict(f"could not reverse the step: {exc.strerror}")
        self._restore_touched_mtimes(d["touched_dirs"])
        return StepOutcome(index, op, "undone")

    def _restore_touched_mtimes(self, touched: dict[str, int]) -> None:
        for rel, mtime_ns in touched.items():
            try:
                fd = self._open_dir(_parts(rel))
            except OSError:
                continue  # the folder is gone; there is nothing to restore (the E3 comparison will say so)
            try:
                self.ops.utime_fd(fd, mtime_ns)
            finally:
                os.close(fd)

    def _verify_after(self, state: PlanState, blocked: bool) -> tuple[str | None, str | None, tuple[str, ...]]:
        """Re-read the whole scope and compare it with the stored pre-plan snapshot (R7)."""
        meta = state.begin.data["pre_snapshot"]
        raw = self.ops.read_file(os.path.join(self.snapshot_dir, meta["file"]))
        if raw is None or hashlib.sha256(raw).hexdigest() != meta["sha256"]:
            return None, "the stored pre-plan snapshot is missing or damaged, so nothing can be verified", ()
        pre = snapshot_from_bytes(raw)
        try:
            now = take(self.scope)
        except Rejected as exc:
            return None, f"the scope could not be re-read: {exc.message}", ()
        level = pre.achieved_level(now)
        if level == "E3":
            return "E3", None, ()
        next_level = {"E2": "E3", "E1": "E2", None: "E1"}[level]
        diffs = tuple(pre.diff(now, next_level, limit=5))
        reason = f"E3 was not reached; highest level that matches: {level or 'none'}. First differences at {next_level}: " + "; ".join(diffs[:3])
        if blocked:
            reason = "the undo stopped at a conflict. " + reason
        return level, reason, diffs

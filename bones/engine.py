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
from typing import Any, Callable, Iterable

from .actions import Action, Chmod, Copy, Mkdir, Move, Plan, Trash, validate_plan
from .approval import Approver, lint_settings_dict, plan_hash as compute_plan_hash, scope_id as compute_scope_id
from .errors import Conflict, Rejected
from .fsstate import Snapshot, read_at, signature, snapshot_from_bytes, snapshot_to_bytes, take
from .ioops import Ops
from .journal import Journal, Record, canonical
from .linter import LintReport, LintSettings, lint
from .manifest import manifest_from_snapshot, state_root as compute_state_root
from .scope import Scope
from .policy import normalize_protected
from .simulate import check_protected, default_enforce_permissions, simulate_plan
from .summary import Summary, SummaryConfig, summarize
from .receipts import ReceiptWriter
from .vault import Vault
from .version import RUNTIME_VERSION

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
    summary: Summary | None = None   # grouped counts and whether confirmation is needed (R11)
    lint: LintReport | None = None   # the three plan-lint rules on the simulated final state (R26); None when no lint settings are set
    plan_hash: str | None = None     # what an approval token binds to (R27); None when the engine has no approver
    state_root: str | None = None    # SHA-256 over the manifest of the scope that was simulated (R23)


@dataclass(frozen=True)
class ApplyResult:
    plan_id: str
    status: str                  # "applied"; "aborted" (a step failed and the earlier steps were rolled back); or "failed"
    steps_done: int              # steps that completed before the failure (for "aborted" they have been undone again)
    failed_step: int | None = None
    error: str | None = None
    rolled_back: bool = False    # True only when every earlier step was reversed AND the whole scope verified at E3
    level: str | None = None     # level reached after the rollback (E3, E2, E1 or None)
    reason: str | None = None    # why the level is below E3, or why no rollback happened


@dataclass(frozen=True)
class RecoveryReport:
    actions: tuple[str, ...] = ()           # what was repaired, finished, discarded or removed
    needs_attention: tuple[str, ...] = ()   # steps recovery could not decide; new plans stay refused until resolved

    @property
    def changed(self) -> bool:
        return bool(self.actions)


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
    recovered: bool = False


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
        elif rec.kind == "recovered":
            if step is not None:
                plan.steps.setdefault(step, StepState()).recovered = True
            if rec.data.get("action") in ("finished", "discarded"):
                plan.failed = True                # an interrupted plan: its done steps can be undone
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
                 enforce_permissions: bool | None = None, recover_on_start: bool = True, rollback_on_failure: bool = True,
                 summary_config: SummaryConfig | None = None, protected_paths: Iterable[str] = (),
                 lint_settings: LintSettings | None = None, approver: Approver | None = None, require_approval: bool = False,
                 policy_hash: str = "", receipts: ReceiptWriter | None = None) -> None:
        self.scope = scope
        self.lint_settings = lint_settings                 # R26; None = no linting (the engine behaves as before)
        if require_approval and approver is None:
            raise ValueError("require_approval needs an approver")
        if not isinstance(policy_hash, str) or len(policy_hash) > 128:
            raise ValueError("policy_hash must be a short text")
        self.approver, self.require_approval, self.policy_hash = approver, require_approval, policy_hash     # R27; no approver = no approval
        self.receipts = receipts                            # R28; None = no receipts (the engine behaves as before)
        self.protected: tuple[tuple[str, ...], ...] = tuple(normalize_protected(p) for p in protected_paths)   # R2, R17; ValueError if malformed
        self.rollback_on_failure = rollback_on_failure
        self.summary_config = summary_config or SummaryConfig()
        self.state_dir = os.path.abspath(state_dir)
        self._check_state_dir_is_outside_the_scope()
        self.ops = ops or Ops()
        self.clock = clock
        self.ids = ids or (lambda: uuid.uuid4().hex)
        self.enforce = default_enforce_permissions() if enforce_permissions is None else enforce_permissions
        self.journal = Journal(self.state_dir, scope_mode=scope.mode, rename_mode=self.ops.rename_mode, ops=self.ops, clock=clock)
        if self.approver is not None:                       # a restart must remember which approvals were used: the journal is the memory
            for rec in self.journal.records():
                if rec.kind == "approval":
                    self.approver.consume(rec.data["nonce_sha256"])
        self.vault = Vault(os.path.join(self.state_dir, "vault"), ops=self.ops, max_bytes=vault_max_bytes,
                           retention_ns=vault_retention_ns, clock=clock)
        self.snapshot_dir = os.path.join(self.state_dir, "snapshots")
        self.last_recovery = RecoveryReport()
        if recover_on_start:                       # R6: decide about any unfinished step before a new plan is accepted
            self.last_recovery = self.recover()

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
        report = lint(snap, plan, sim, self.lint_settings, self.enforce) if self.lint_settings is not None else None
        root, phash = self._approval_binding(plan, snap)
        return Preview(True, plan.risk_badge.value, tuple(c.value for c in plan.controls), vault_bytes,
                       summary=summarize(plan, self.summary_config), lint=report, plan_hash=phash, state_root=root)

    def _approval_binding(self, plan: Plan, snap: Snapshot) -> tuple[str | None, str | None]:
        """(state root, plan hash) of the plan as simulated, or (None, None) when there is no approver. The root comes from the SAME snapshot
        the simulator used, so what is approved is exactly what was simulated."""
        if self.approver is None:
            return None, None
        root = compute_state_root(manifest_from_snapshot(snap))
        lint_dict = lint_settings_dict(self.lint_settings)
        return root, compute_plan_hash(plan.to_dict()["actions"], compute_scope_id(self.scope.root_path), lint_dict, root, self.policy_hash, RUNTIME_VERSION)

    def _validate_and_simulate(self, plan_dict: Any):
        plan = validate_plan(plan_dict)
        snap = take(self.scope)
        sim = simulate_plan(snap, plan, umask=_current_umask(), enforce_permissions=self.enforce, protected=self.protected)
        if not sim.ok:
            bad = sim.steps[sim.failed_step]
            raise Rejected(bad.rule or "R3.rejected", bad.message, step=sim.failed_step)
        return plan, snap, sim

    def _unfinished(self) -> PlanState | None:
        for state in self.plans().values():
            if state.status in ("open", "undoing"):
                return state
        return None

    def apply(self, plan_dict: Any, *, plan_id: str | None = None, confirmed: bool = False, approval: str | None = None) -> ApplyResult:
        """Run a plan (see `_apply`). When a receipt writer is set, every plan that FINISHES, applied, aborted or failed, gets one signed
        receipt (R28). A refused plan changed nothing and gets none."""
        if self.receipts is None:
            return self._apply(plan_dict, plan_id=plan_id, confirmed=confirmed, approval=approval)
        started = self.clock()
        root_before = self._state_root_now()
        result = self._apply(plan_dict, plan_id=plan_id, confirmed=confirmed, approval=approval)
        self._write_receipt(plan_dict, result, started, root_before)
        return result

    def _state_root_now(self) -> str:
        return compute_state_root(manifest_from_snapshot(take(self.scope)))

    def _write_receipt(self, plan_dict: Any, result: ApplyResult, started: int, root_before: str) -> None:
        state = self.plans()[result.plan_id]
        steps = []
        for index in sorted(state.steps):
            st = state.steps[index]
            if st.intent is None:
                continue
            where = {k: st.intent.data[k] for k in ("src", "dst", "path") if k in st.intent.data}       # an E2 signature has no names: say WHERE
            steps.append({"step": index, "op": st.intent.data.get("op"), **where, "before": st.intent.data.get("pre"),
                          "after": st.done.data.get("post") if st.done is not None else None,
                          "result": "undone" if st.undone else "done" if st.done is not None else "failed"})
        approval = next((r for r in self.journal.records() if r.kind == "approval" and r.data.get("plan_id") == result.plan_id), None)
        meta = plan_dict if isinstance(plan_dict, dict) else {}
        self.receipts.append({
            "plan_id": result.plan_id, "intent": str(meta.get("intent") or "")[:1000], "planner": str(meta.get("planner") or "")[:1000],
            "status": result.status, "scope_mode": self.scope.mode, "rename_mode": self.ops.rename_mode,
            "state_root_before": root_before, "state_root_after": self._state_root_now(),
            "approval_nonce_sha256": approval.data["nonce_sha256"] if approval else None, "steps": steps,
            "journal": {"records": len(self.journal.records()), "head": self.journal.head},
            "runtime_version": RUNTIME_VERSION, "started_ns": started})

    def _apply(self, plan_dict: Any, *, plan_id: str | None = None, confirmed: bool = False, approval: str | None = None) -> ApplyResult:
        """Run a plan. Rejected (nothing changed, nothing journaled) if it fails validation, simulation or the vault capacity
        check. Otherwise returns "applied", or "failed" with the failing step (earlier steps stay done; see undo)."""
        unfinished = self._unfinished()
        if unfinished is not None:
            raise Conflict(f"plan {unfinished.plan_id} is unfinished ({unfinished.status}); recover or finish it first")
        plan, snap, sim = self._validate_and_simulate(plan_dict)
        checked = None
        if approval is not None and self.approver is None:
            raise Rejected("R27.no_approver", "an approval token was given but this engine has no approver; nothing was run")
        if self.approver is not None:                                # R27: the token is bound to this plan on this state of the folder
            if approval is None:
                if self.require_approval:
                    raise Rejected("R27.approval_required", "this engine runs only plans a person approved; ask for an approval first")
            else:
                root, phash = self._approval_binding(plan, snap)
                checked = self.approver.check(approval, phash, expected_state_root=root)
        summary = summarize(plan, self.summary_config)
        if summary.needs_confirmation and not confirmed:          # R11: a plan that can run, but is large, waits for a yes
            raise Rejected("R11.confirmation_required",
                           f"this plan has {summary.total} actions, more than {summary.confirm_above}: it needs an additional confirmation")
        if self.lint_settings is not None:                          # R26: findings that BLOCK cannot be confirmed away; the others need a yes
            report = lint(snap, plan, sim, self.lint_settings, self.enforce)
            if report.blocked:
                raise Rejected("R26.blocked_by_lint", report.explain())
            if report.needs_confirmation and not confirmed:
                raise Rejected("R26.confirmation_required", report.explain())
        vault_bytes = self._vault_bytes(snap, plan, sim.states)
        self.vault.check_capacity(vault_bytes)                      # R12: before anything changes
        plan_id = self.ids() if plan_id is None else plan_id
        if not (isinstance(plan_id, str) and _ID.fullmatch(plan_id)):
            raise Rejected("R1.bad_plan_id", "a plan id is 8 to 64 lowercase hex characters")

        if checked is not None:                                      # the nonce is written down BEFORE the plan starts: a crash cannot make it reusable
            self.journal.append("approval", {"plan_id": plan_id, "nonce_sha256": checked.nonce_sha256, "plan_hash": checked.plan_hash})
            self.approver.consume(checked.nonce_sha256)
        pre = snapshot_to_bytes(snap)
        self.ops.makedirs(self.snapshot_dir)
        self.ops.write_atomic(os.path.join(self.snapshot_dir, f"{plan_id}.pre.json"), pre)   # durable BEFORE plan_begin
        meta = plan_dict if isinstance(plan_dict, dict) else {}
        self.journal.append("plan_begin", {
            "plan_id": plan_id, "intent": str(meta.get("intent") or ""), "planner": str(meta.get("planner") or ""),
            "steps": len(plan.actions), "plan_sha256": hashlib.sha256(canonical(plan.to_dict())).hexdigest(),
            "pre_snapshot": {"file": f"{plan_id}.pre.json", "sha256": hashlib.sha256(pre).hexdigest(), "entries": len(snap)},
            "vault_bytes": vault_bytes, "umask": _current_umask(), "confirmed": bool(confirmed),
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
        """A step failed during execution (R4): journal it, then, unless switched off, roll the plan back."""
        text = (exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc))[:300]
        self.journal.append("step_failed", {"plan_id": plan_id, "step": step, "error": text})
        if not self.rollback_on_failure:
            return ApplyResult(plan_id, "failed", done, failed_step=step, error=text, reason="rollback is switched off")
        return self._roll_back(plan_id, step, done, text)

    def _roll_back(self, plan_id: str, step: int, done: int, text: str) -> ApplyResult:
        state = self.plans()[plan_id]
        failing = state.steps.get(step)
        if failing is not None and failing.intent is not None and failing.done is None and not failing.recovered:
            verdict, note = self._resolve_step(plan_id, step, failing)     # did the failing step take effect after all? clean up what it left
            if verdict == "unclear":
                return ApplyResult(plan_id, "failed", done, failed_step=step, error=text,
                                   reason=f"the failing step could not be cleaned up ({note}); nothing was rolled back")
            state = self.plans()[plan_id]
        outcomes, blocked = self._undo_steps(state)
        level, reason, diffs = self._verify_after(state, blocked)
        if blocked:                                                          # someone changed what the plan left: keep their change
            conflict = next(o for o in outcomes if o.result == "conflict")
            return ApplyResult(plan_id, "failed", done, failed_step=step, error=text, level=level,
                               reason=f"the rollback stopped at step {conflict.step}: {conflict.detail}. {reason or ''}".strip())
        rolled_back = level == "E3"
        self.journal.append("plan_aborted", {"plan_id": plan_id, "failed_step": step, "rolled_back": rolled_back, "level": level,
                                             "reason": reason, "differences": list(diffs)})
        return ApplyResult(plan_id, "aborted", done, failed_step=step, error=text, rolled_back=rolled_back, level=level, reason=reason)

    def _undo_steps(self, state: PlanState) -> tuple[list[StepOutcome], bool]:
        """Reverse every done step of `state` that is not undone yet, last to first; stop at the first conflict."""
        outcomes: list[StepOutcome] = []
        todo = sorted((i for i, s in state.steps.items() if s.done is not None and not s.undone), reverse=True)   # last to first
        for index in todo:
            outcome = self._undo_step(state, index, state.steps[index])
            outcomes.append(outcome)
            if outcome.result == "conflict":
                return outcomes, True
            self.journal.append("undone", {"plan_id": state.plan_id, "step": index})
        return outcomes, False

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
        if self.protected:
            check_protected(self.protected, action, self.scope.resolve)    # the live check, in case the disk changed since the preview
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

    # --- recovery (R6) -------------------------------------------------------------------------------------------------
    def _sig_safe(self, parts: Parts) -> str | None:
        try:
            return self._sig_at(parts)
        except (FileNotFoundError, NotADirectoryError):
            return None

    def _already_reverted(self, d: dict[str, Any]) -> bool:
        """True when the disk already looks the way undoing this step would leave it."""
        op = d["op"]
        if op == "mkdir":
            return self._sig_safe(_parts(d["path"])) is None
        if op == "move":
            return self._sig_safe(_parts(d["dst"])) is None and d["pre"] is not None and self._sig_safe(_parts(d["src"])) == d["pre"]
        if op == "copy":
            return self._sig_safe(_parts(d["dst"])) is None
        if op == "chmod":
            parts = _parts(d["path"])
            try:
                parent = self._open_dir(parts[:-1])
            except OSError:
                return False
            try:
                mode = stat.S_IMODE(self.ops.lstat_at(parent, parts[-1]).st_mode)
            except OSError:
                return False
            finally:
                os.close(parent)
            return mode == d["old_mode"] and self._sig_safe(parts) == d["pre"]
        if op == "trash":
            return d["pre"] is not None and self._sig_safe(_parts(d["path"])) == d["pre"]
        return False

    def _remaining_is_covered_by_the_vault(self, parts: Parts, vault_id: str) -> bool:
        """True when everything still at `parts` is an unchanged part of the vault copy (a removal that was cut short)."""
        if not self.vault.has(vault_id) or self.vault.verify(vault_id):
            return False
        covered = {tuple(e["p"]): e for e in self.vault.manifest(vault_id)["entries"]}
        remaining = self._object(parts) or {}
        for rel, entry in remaining.items():
            saved = covered.get(rel)
            if saved is None or saved["kind"] != entry.kind:
                return False
            if entry.kind == "file" and saved["digest"] != entry.digest:
                return False
            if entry.kind == "symlink" and saved["target"] != entry.target:
                return False
        return True

    def _decide(self, d: dict[str, Any]) -> tuple[str, str | None, str]:
        """Did an unfinished step take effect? Returns (verdict, post signature, note); verdict is "taken", "not_taken" or
        "unclear". Also removes what a half-finished effect left behind (a partial copy, the rest of a cut-short removal)."""
        op = d["op"]
        if op == "mkdir":
            sig = self._sig_safe(_parts(d["path"]))
            return ("taken", sig, "the folder exists") if sig is not None else ("not_taken", None, "the folder was not created")
        if op == "move":
            src, dst = _parts(d["src"]), _parts(d["dst"])
            s_src, s_dst = self._sig_safe(src), self._sig_safe(dst)
            if s_dst == d["pre"] and s_src is None:
                return "taken", s_dst, "the item is at its new place"
            if s_src == d["pre"] and s_dst is None:
                return "not_taken", None, "the item is still at its old place"
            if s_src == d["pre"]:
                return "not_taken", None, "the item is still at its old place (the destination belongs to someone else)"
            return "unclear", None, f"{d['src']!r} is not where it was and not at {d['dst']!r}"
        if op == "copy":
            dst = _parts(d["dst"])
            s_dst = self._sig_safe(dst)
            if s_dst is None:
                return "not_taken", None, "no copy was made"
            if s_dst == d["pre"]:
                return "taken", s_dst, "the copy is complete"
            parent = self._open_dir(dst[:-1])
            try:
                self.ops.remove_tree_at(parent, dst[-1])      # the destination was free before this step, so this is our partial copy
                self.ops.fsync(parent)
            finally:
                os.close(parent)
            self._restore_touched_mtimes(d["touched_dirs"])   # creating and removing it changed the folder's time (found by the crash sweep)
            return "not_taken", None, "a partial copy was removed"
        if op == "chmod":
            parts = _parts(d["path"])
            parent = self._open_dir(parts[:-1])
            try:
                mode = stat.S_IMODE(self.ops.lstat_at(parent, parts[-1]).st_mode)
            except OSError:
                return "unclear", None, f"{d['path']!r} cannot be inspected"
            finally:
                os.close(parent)
            if mode == int(d["action"]["mode"], 8) and mode != d["old_mode"]:
                return "taken", self._sig_safe(parts), "the mode was changed"
            if mode == d["old_mode"]:
                return "not_taken", None, "the mode is unchanged"
            return "unclear", None, f"{d['path']!r} has mode {mode:o}, neither the old nor the new one"
        if op == "trash":
            parts, vault_id = _parts(d["path"]), d["vault_id"]
            current = self._sig_safe(parts)
            if current is None:
                if self.vault.has(vault_id) and not self.vault.verify(vault_id):
                    return "taken", None, "the original is gone and the vault copy is complete"
                return "unclear", None, f"{d['path']!r} is gone and the vault copy is missing or damaged: the data may be lost"
            if current == d["pre"]:
                return "not_taken", None, "the original is untouched"
            if self._remaining_is_covered_by_the_vault(parts, vault_id):
                parent = self._open_dir(parts[:-1])
                try:
                    self.ops.remove_tree_at(parent, parts[-1])      # finish the removal the complete vault copy already covers
                    self.ops.fsync(parent)
                finally:
                    os.close(parent)
                return "taken", None, "the removal was cut short and has been finished"
            return "unclear", None, f"{d['path']!r} was changed by someone else while the plan was running"
        return "unclear", None, f"unknown operation {op!r}"

    def _resolve_step(self, plan_id: str, index: int, step: StepState) -> tuple[str, str]:
        """Decide and journal one unfinished step. Returns (verdict, note)."""
        d = step.intent.data  # type: ignore[union-attr]
        try:
            verdict, post, note = self._decide(d)
        except OSError as exc:
            return "unclear", f"could not inspect the disk ({exc.strerror})"
        if verdict == "unclear":
            return verdict, note
        if verdict == "taken":
            self.journal.append("done", {"plan_id": plan_id, "step": index, "post": post})
            action = "finished"
        else:
            if d["op"] == "trash":
                self.vault.discard(d["vault_id"])
            # whatever a cut-short effect (or a lost directory entry) did to the folders' times, put the recorded ones back:
            # found by P15, where the disk model removed an unsynced copy but left its folder's changed mtime
            self._restore_touched_mtimes(d["touched_dirs"])
            action = "discarded"
        self.journal.append("recovered", {"plan_id": plan_id, "step": index, "action": action, "note": note, "orphans_removed": []})
        return verdict, note

    def recover(self) -> RecoveryReport:
        """R6: repair the journal tail, decide about every unfinished step (finish or discard it), resume an interrupted
        undo, remove orphans and litter. Idempotent. New plans stay refused while a step is undecided."""
        actions: list[str] = []
        attention: list[str] = []
        if self.journal.torn_tail or self.journal.verify().unanchored or self.journal._broken:
            removed = self.journal.repair_torn_tail()
            actions.append("removed a partial journal record" if removed else "re-anchored the journal")
        for pid, state in list(self.plans().items()):
            if state.status == "undoing":
                try:
                    result = self.undo(pid)
                    actions.append(f"plan {pid}: resumed the interrupted undo ({result.status})")
                except (Rejected, Conflict) as exc:
                    attention.append(f"plan {pid}: could not resume the undo: {exc}")
                continue
            if state.status not in ("open", "failed"):
                continue
            blocked = False
            for index in sorted(state.steps):
                step = state.steps[index]
                if step.intent is not None and step.done is None and not step.recovered:
                    verdict, note = self._resolve_step(pid, index, step)
                    if verdict == "unclear":
                        attention.append(f"plan {pid} step {index}: {note}")
                        blocked = True
                        break
                    actions.append(f"plan {pid} step {index}: {'finished' if verdict == 'taken' else 'discarded'} ({note})")
            if blocked:
                continue
            state = self.plans()[pid]
            if state.status == "open":
                finished = sum(1 for s in state.steps.values() if s.done is not None)
                if finished == state.begin.data["steps"]:
                    self.journal.append("plan_end", {"plan_id": pid, "steps_done": finished})
                    actions.append(f"plan {pid}: all steps were done; marked as ended")
                else:
                    self.journal.append("recovered", {"plan_id": pid, "step": None, "action": "discarded",
                                                      "note": "the plan was interrupted before its last step", "orphans_removed": []})
                    actions.append(f"plan {pid}: interrupted after {finished} of {state.begin.data['steps']} steps")
        cleaned = self._housekeeping()
        if cleaned:
            self.journal.append("recovered", {"plan_id": None, "step": None, "action": "cleaned", "note": "orphans and temporary files",
                                              "orphans_removed": cleaned[:40]})
            actions.extend(f"removed {item}" for item in cleaned)
        self.last_recovery = RecoveryReport(tuple(actions), tuple(attention))
        return self.last_recovery

    def _housekeeping(self) -> list[str]:
        removed: list[str] = []
        states = self.plans()
        protected = {s.intent.data["vault_id"] for st in states.values() for s in st.steps.values()
                     if s.done is not None and not s.undone and s.intent is not None and "vault_id" in s.intent.data}
        for item_id in self.vault.remove_orphans():
            removed.append(f"half-written vault copy {item_id}")
        for item_id in self.vault.items():
            if item_id not in protected:
                self.vault.discard(item_id)
                removed.append(f"unreferenced vault copy {item_id}")
        for folder in (self.state_dir, self.snapshot_dir):
            if not os.path.isdir(folder):
                continue
            fd = self.ops.open_dir(folder)
            try:
                for name in self.ops.listdir(fd):
                    stale = name.endswith(".tmp") or (folder == self.snapshot_dir and name.endswith(".pre.json") and name[:-9] not in states)
                    if stale and stat.S_ISREG(self.ops.lstat_at(fd, name).st_mode):
                        self.ops.unlink_at(fd, name)
                        removed.append(f"{os.path.basename(folder)}/{name}")
            finally:
                os.close(fd)
        for parts in self._find_restore_litter():
            parent = self._open_dir(parts[:-1])
            try:
                self.ops.remove_tree_at(parent, parts[-1])
                self.ops.fsync(parent)
            finally:
                os.close(parent)
            removed.append(f"interrupted restore {_rel(parts)}")
        return removed

    def _find_restore_litter(self) -> list[Parts]:
        found: list[Parts] = []
        pattern = re.compile(r"\.bones-restore-[0-9a-f]{8,64}")

        def walk(fd: int, parts: Parts, depth: int) -> None:
            if depth > 64:
                return
            for name in self.ops.listdir(fd):
                try:
                    st = self.ops.lstat_at(fd, name)
                except OSError:
                    continue
                if pattern.fullmatch(name):
                    found.append((*parts, name))
                elif stat.S_ISDIR(st.st_mode):
                    try:
                        child = self.ops.open_dir_at(fd, name)
                    except OSError:
                        continue
                    try:
                        walk(child, (*parts, name), depth + 1)
                    finally:
                        os.close(child)

        root = os.dup(self.scope.root_fd)
        try:
            walk(root, (), 0)
        finally:
            os.close(root)
        return found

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
        outcomes, blocked = self._undo_steps(state)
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
            if self._already_reverted(d):          # an interrupted undo, or the user already did it: nothing left to do
                if op == "trash":
                    self.vault.discard(d["vault_id"])
                self._restore_touched_mtimes(d["touched_dirs"])
                return StepOutcome(index, op, "undone", "already in the state undo would produce")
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

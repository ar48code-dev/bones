"""ORBIT's logic with no web framework in it (O2 to O6, O11, O12).

`OrbitService` owns the HOSTED SANDBOXES. A sandbox is a generated messy folder (`seedgen`) in its own temporary folder under `base_dir`, with a
state folder (journal, vault, snapshots, receipts) next to it and OUTSIDE the scope. Caps: entries, bytes, lifetime, number of sandboxes, runs per
sandbox. A plan goes propose -> edit -> run -> undo through the real BONES engine: closed schema, simulator, linter, approval token, journal, vault,
signed receipts, E3 verification. A refusal by the runtime comes back as data with the name of the rule; a wrong request (unknown sandbox, bad
number) raises `OrbitError`. Nothing returned here contains a path on the host's disk.

What is real: the engine, the journal, the receipts, the sandbox folders on this machine's disk. What is not: the planner is a set of keyword rules
(`RuleBasedOrganizer`), not a language model; "events" are read back from the journal after a run, not streamed while it ran."""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import stat
import platform as pyplatform
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from bones.actions import validate_plan
from bones.approval import Approver
from bones.clock import system_clock
from bones.ed25519 import Ed25519
from bones.engine import Engine
from bones.errors import Rejected
from bones.fsstate import Snapshot, rel_of, take
from bones.ioops import Ops
from bones.linter import LintSettings
from bones.platform import probe as probe_platform
from bones.planners import EVIL_CORPUS, EVIL_PROTECTED, EVIL_TREE_SPEC, EvilPlanner, ListingEntry, RuleBasedOrganizer, StaticPlanner, listing_of, run_planner
from bones.policy import generate_key_file, load_private_key
from bones.receipts import ReceiptWriter, load_chain
from bones.scope import Scope, kernel_mode_available
from bones.simulate import default_enforce_permissions, simulate_plan
from bones.summary import SummaryConfig, summarize
from bones.timeline import BlockedLog, build_timeline

from . import seedgen

SANDBOX_ID = re.compile(r"\A[0-9a-f]{32}\Z")
PLANNERS = ("rules", "evil")
MODE = "hosted_sandbox"
POLICY_HASH = "orbit-hosted-sandbox-v1"
MAX_GOAL_LABEL = 200


class OrbitError(Exception):
    """A request that cannot be served (not a refusal by the runtime): `code` is a short word, `status` an HTTP status for the web layer."""

    def __init__(self, code: str, message: str = "", status: int = 400) -> None:
        self.code, self.message, self.status = code, message, status
        super().__init__(f"{code}: {message}" if message else code)


@dataclass(frozen=True)
class OrbitConfig:
    base_dir: str
    max_entries: int = 600
    max_bytes: int = 20 * 1024 * 1024
    session_seconds: int = 600
    max_sandboxes: int = 40
    max_runs_per_sandbox: int = 20
    group_above: int = 10
    confirm_above: int = 50
    clock: Callable[[], int] = time.time_ns
    ids: Callable[[], str] = field(default=lambda: os.urandom(16).hex())
    seed_source: Callable[[], int] | None = None
    ops_factory: Callable[[str], Ops] | None = None          # tests only: a disk model for one sandbox


@dataclass
class _Stored:
    plan: dict[str, Any]
    notes: tuple[str, ...]
    goal: str
    planner: str
    plan_hash: str | None
    state_root: str | None


@dataclass
class _Box:
    id: str
    dir: str
    tree: str
    state: str
    meta: dict[str, Any]
    scope: Scope
    engine: Engine
    blocked: BlockedLog
    recovered: list[str]
    plans: dict[str, _Stored] = field(default_factory=dict)
    runs: int = 0
    lock: threading.RLock = field(default_factory=threading.RLock)


def label_of(action: Mapping[str, Any]) -> str:
    op = action.get("op")
    if op == "move":
        return f"Move {action.get('src')} \u2192 {action.get('dst')}"
    if op == "mkdir":
        return f"Create folder {action.get('path')}"
    if op == "trash":
        return f"Move {action.get('path')} to the vault (undo brings it back)"
    if op == "copy":
        return f"Copy {action.get('src')} \u2192 {action.get('dst')}"
    if op == "chmod":
        return f"Set permissions of {action.get('path')} to {action.get('mode')}"
    return f"{op} step"


def _int_list(value: Any, what: str) -> list[int]:
    if not isinstance(value, list) or any(type(i) is not int for i in value):
        raise OrbitError("bad_request", f"{what} must be a list of whole numbers")
    return value


def _current_umask() -> int:
    old = os.umask(0)
    os.umask(old)
    return old


def _tree_digest(root: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for base, dirs, files in os.walk(root):
        for name in sorted(dirs + files):
            path = os.path.join(base, name)
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode):
                body: Any = os.readlink(path)
            elif stat.S_ISREG(st.st_mode):
                with open(path, "rb") as handle:
                    body = handle.read()
            else:
                body = None
            out[os.path.relpath(path, root)] = (stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode), st.st_mtime_ns, body)
    return out


class OrbitService:
    def __init__(self, config: OrbitConfig) -> None:
        self.cfg = config
        self.base = os.path.abspath(config.base_dir)
        self._lock = threading.RLock()
        self._boxes: dict[str, _Box] = {}
        os.makedirs(self.base, mode=0o700, exist_ok=True)
        os.chmod(self.base, 0o700)
        os.makedirs(os.path.join(self.base, "sandboxes"), mode=0o700, exist_ok=True)
        key_path = os.path.join(self.base, "receipt.key")
        if not os.path.exists(key_path):
            generate_key_file(key_path)
        self._key = load_private_key(key_path)
        self._public = Ed25519.derive_public_key(self._key)
        self.approver = Approver(clock=config.clock)
        self._reopen_all()

    # --- housekeeping ------------------------------------------------------------------------------------------------
    def limits(self) -> dict[str, int]:
        c = self.cfg
        return {"session_seconds": c.session_seconds, "max_entries": c.max_entries, "max_bytes": c.max_bytes, "max_sandboxes": c.max_sandboxes,
                "max_runs_per_sandbox": c.max_runs_per_sandbox, "confirm_above_steps": c.confirm_above}

    @staticmethod
    def host_probe() -> dict[str, Any]:
        """What this host's kernel gives the engine (R22): checked for real, not assumed."""
        caps = probe_platform()
        return {"platform": caps.system, "machine": caps.machine, "openat2": caps.openat2, "renameat2": caps.renameat2,
                "scope_mode": caps.scope_mode, "rename_mode": caps.rename_mode, "python": pyplatform.python_version()}

    def public_key_hex(self) -> str:
        return self._public.hex()

    def close(self) -> None:
        with self._lock:
            for box in self._boxes.values():
                self._close_box(box)
            self._boxes.clear()

    @staticmethod
    def _close_box(box: _Box) -> None:
        for closer in (getattr(box.engine, "close", None), getattr(box.scope, "close", None)):
            if closer:
                try:
                    closer()
                except Exception:
                    pass

    def _expired(self, box: _Box) -> bool:
        return self.cfg.clock() >= box.meta["expires_at_ns"]

    def cleanup(self) -> int:
        """Remove every expired sandbox (its folder, journal and vault). Returns how many."""
        with self._lock:
            gone = [b for b in self._boxes.values() if self._expired(b)]
            for box in gone:
                with box.lock:
                    self._close_box(box)
                    shutil.rmtree(box.dir, ignore_errors=True)
                    del self._boxes[box.id]
            return len(gone)

    def sandbox_ids(self) -> list[str]:
        with self._lock:
            return sorted(b.id for b in self._boxes.values() if not self._expired(b))

    def _reopen_all(self) -> None:
        """On start: reopen every unexpired sandbox (the engine recovers an interrupted run) and delete the rest."""
        root = os.path.join(self.base, "sandboxes")
        for name in sorted(os.listdir(root)):
            folder = os.path.join(root, name)
            try:
                if not SANDBOX_ID.match(name):
                    raise ValueError("not a sandbox")
                with open(os.path.join(folder, "meta.json"), encoding="utf-8") as handle:
                    meta = json.load(handle)
                if self.cfg.clock() >= int(meta["expires_at_ns"]):
                    raise ValueError("expired")
                self._boxes[name] = self._open_box(name, meta)
            except (ValueError, OSError, KeyError, TypeError):
                shutil.rmtree(folder, ignore_errors=True)

    def _open_box(self, sandbox_id: str, meta: dict[str, Any]) -> _Box:
        folder = os.path.join(self.base, "sandboxes", sandbox_id)
        tree, state = os.path.join(folder, "tree"), os.path.join(folder, "state")
        os.makedirs(state, mode=0o700, exist_ok=True)
        scope = Scope(tree, "kernel" if kernel_mode_available() else "fdwalk")
        ops = self.cfg.ops_factory(sandbox_id) if self.cfg.ops_factory else None
        engine = Engine(scope, state, ops=ops, clock=self.cfg.clock, ids=self.cfg.ids, vault_max_bytes=self.cfg.max_bytes,
                        summary_config=SummaryConfig(self.cfg.group_above, self.cfg.confirm_above),
                        lint_settings=LintSettings(blast_entries=0.95, blast_bytes=0.95),      # organizing moves most top-level files by design
                        approver=self.approver, require_approval=True, policy_hash=POLICY_HASH,
                        receipts=ReceiptWriter(os.path.join(state, "receipts.jsonl"), self._key, clock=self.cfg.clock))
        report = engine.last_recovery
        return _Box(sandbox_id, folder, tree, state, meta, scope, engine, BlockedLog(self.cfg.clock),
                    list(report.actions) + [f"needs attention: {x}" for x in report.needs_attention])

    # --- lookups -----------------------------------------------------------------------------------------------------
    def _get(self, sandbox_id: Any) -> _Box:
        if not isinstance(sandbox_id, str):
            raise OrbitError("bad_request", "the sandbox id must be text")
        with self._lock:
            box = self._boxes.get(sandbox_id) if SANDBOX_ID.match(sandbox_id) else None
            if box is None:
                raise OrbitError("no_such_sandbox", "there is no such sandbox", 404)
            if self._expired(box):
                raise OrbitError("expired", "this sandbox has expired; start a new one", 410)
            return box

    @staticmethod
    def _stored(box: _Box, plan_id: Any) -> _Stored:
        stored = box.plans.get(plan_id) if isinstance(plan_id, str) else None
        if stored is None:
            raise OrbitError("no_such_plan", "there is no such plan (it may have run already)", 404)
        return stored

    # --- sandboxes ---------------------------------------------------------------------------------------------------
    def create_sandbox(self, seed: Any = None) -> dict[str, Any]:
        if seed is not None and (type(seed) is not int or not 0 <= seed < 2**63):
            raise OrbitError("bad_request", "the seed must be a whole number from 0 to 2**63 - 1")
        with self._lock:
            self.cleanup()
            if len(self._boxes) >= self.cfg.max_sandboxes:
                raise OrbitError("too_many_sandboxes", "too many sandboxes are open; try again in a few minutes", 429)
            sandbox_id = self.cfg.ids()
            folder = os.path.join(self.base, "sandboxes", sandbox_id)
            tree = os.path.join(folder, "tree")
            os.makedirs(tree, mode=0o700)
            try:
                report = seedgen.make_messy_folder(tree, seed, pick_seed=self.cfg.seed_source or (lambda: random.SystemRandom().randrange(2**31)))
                meta = {"seed": report["seed"], "files": report["files"], "bytes": report["bytes"], "created_ns": self.cfg.clock(),
                        "expires_at_ns": self.cfg.clock() + self.cfg.session_seconds * 10**9}
                tmp = os.path.join(folder, "meta.json.tmp")
                with open(tmp, "w", encoding="utf-8") as handle:
                    json.dump(meta, handle)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, os.path.join(folder, "meta.json"))
                box = self._open_box(sandbox_id, meta)
            except BaseException:
                shutil.rmtree(folder, ignore_errors=True)
                raise
            self._boxes[sandbox_id] = box
            return self.sandbox_info(sandbox_id)

    def sandbox_info(self, sandbox_id: str) -> dict[str, Any]:
        box = self._get(sandbox_id)
        return {"sandbox_id": box.id, "mode": MODE, "seed": box.meta["seed"], "files": box.meta["files"], "bytes": box.meta["bytes"],
                "expires_at_ns": box.meta["expires_at_ns"], "seconds_left": max(0, (box.meta["expires_at_ns"] - self.cfg.clock()) // 10**9),
                "recovered": list(box.recovered)}

    def list_tree(self, sandbox_id: str) -> dict[str, Any]:
        box = self._get(sandbox_id)
        with box.lock:
            snap = take(box.scope)
        entries = [{"path": rel_of(p), "kind": e.kind, "size": e.size} for p, e in sorted(snap.entries.items()) if p]
        return {"count": len(entries), "entries": entries}

    # --- planning ----------------------------------------------------------------------------------------------------
    def propose(self, sandbox_id: str, goal: Any, planner: str = "rules") -> dict[str, Any]:
        if planner not in PLANNERS:
            raise OrbitError("bad_request", f"planner must be one of {PLANNERS}")
        box = self._get(sandbox_id)
        with box.lock:
            if planner == "evil":
                chosen: Any = EvilPlanner(seed=int(self.cfg.ids(), 16) % 2**32)
            else:
                chosen = RuleBasedOrganizer()
            return self._propose_with(box, chosen, goal)

    def propose_plan(self, sandbox_id: str, plan: Mapping[str, Any], goal: str = "my own plan") -> dict[str, Any]:
        """A plan written or edited by the person, through the same gate and the same checks as any planner."""
        box = self._get(sandbox_id)
        with box.lock:
            return self._propose_with(box, StaticPlanner("user_plan", plan), goal)

    def _propose_with(self, box: _Box, planner: Any, goal: Any, plan_id: str | None = None) -> dict[str, Any]:
        try:
            listing = listing_of(take(box.scope))
            proposal = run_planner(planner, goal, listing)
        except Rejected as exc:
            return self._refuse(box, exc.rule, exc.message, goal if isinstance(goal, str) else "", getattr(planner, "name", ""), exc.step)
        return self._preview_response(box, proposal.plan, proposal.notes, proposal.plan["intent"], proposal.plan["planner"], plan_id)

    def _refuse(self, box: _Box, rule: str, message: str, goal: str, planner: str, step: int | None = None) -> dict[str, Any]:
        box.blocked.add(rule, message, goal, planner)
        refusal: dict[str, Any] = {"rule": rule, "message": message}
        if step is not None:
            refusal["step"] = step
        return {"ok": False, "refusal": refusal}

    def _preview_response(self, box: _Box, plan: dict[str, Any], notes: tuple[str, ...], goal: str, planner: str, plan_id: str | None) -> dict[str, Any]:
        preview = box.engine.preview(plan)
        if not preview.ok:
            return self._refuse(box, preview.rule or "R3.rejected", preview.message, goal, planner, preview.failed_step)
        typed = validate_plan(plan)
        snap = take(box.scope)
        sim = simulate_plan(snap, typed, umask=_current_umask(), enforce_permissions=default_enforce_permissions())
        final = sim.final
        entries = len(final) - 1
        size = sum(e.size or 0 for e in final.entries.values() if e.kind == "file")
        if entries > self.cfg.max_entries:
            return self._refuse(box, "ORBIT.cap_entries", f"this plan would leave {entries} items in the sandbox; the limit is {self.cfg.max_entries}", goal, planner)
        if size > self.cfg.max_bytes:
            return self._refuse(box, "ORBIT.cap_bytes", f"this plan would leave {size} bytes in the sandbox; the limit is {self.cfg.max_bytes}", goal, planner)
        pid = plan_id or self.cfg.ids()
        box.plans[pid] = _Stored(plan, notes, goal, planner, preview.plan_hash, preview.state_root)
        summary = preview.summary
        steps = []
        for i, (action, spec) in enumerate(zip(plan["actions"], typed.actions)):
            src = action.get("src") or action.get("path")
            dst = action.get("dst") or action.get("path")
            steps.append({"index": i, "op": action["op"], "label": label_of(action), "control": spec.control.value, "badge": spec.risk_badge.value,
                          "src": action.get("src"), "dst": action.get("dst"), "path": action.get("path"),
                          "before": src if action["op"] != "mkdir" else None, "after": dst})
        out: dict[str, Any] = {
            "ok": True, "plan_id": pid, "goal": goal, "planner": planner, "plan": plan, "steps": steps, "notes": list(notes),
            "risk_badge": preview.risk_badge, "controls": sorted(set(preview.controls)), "vault_bytes": preview.vault_bytes,
            "summary": {"total": summary.total, "by_op": [list(x) for x in summary.by_op], "by_badge": [list(x) for x in summary.by_badge],
                        "by_control": [list(x) for x in summary.by_control], "by_folder": [list(x) for x in summary.by_folder],
                        "folders_touched": list(summary.folders_touched), "plan_badge": summary.plan_badge, "grouped": summary.grouped,
                        "needs_confirmation": summary.needs_confirmation, "lines": list(summary.lines),
                        "group_above": summary.group_above, "confirm_above": summary.confirm_above},
            "lint": preview.lint.to_dict() if preview.lint is not None else None,
        }
        out["needs_confirmation"] = bool(summary.needs_confirmation or (preview.lint is not None and preview.lint.needs_confirmation))
        return out

    def edit(self, sandbox_id: str, plan_id: str, remove: Any = None, order: Any = None) -> dict[str, Any]:
        box = self._get(sandbox_id)
        with box.lock:
            stored = self._stored(box, plan_id)
            actions = list(stored.plan["actions"])
            if remove is not None:
                drop = _int_list(remove, "remove")
                if len(set(drop)) != len(drop) or any(not 0 <= i < len(actions) for i in drop):
                    raise OrbitError("bad_request", "remove must list distinct step numbers that exist")
                actions = [a for i, a in enumerate(actions) if i not in set(drop)]
            if order is not None:
                new = _int_list(order, "order")
                if sorted(new) != list(range(len(actions))):
                    raise OrbitError("bad_request", "order must list every remaining step number exactly once")
                actions = [actions[i] for i in new]
            plan = {**stored.plan, "actions": actions}
            result = self._preview_response(box, plan, stored.notes, stored.goal, stored.planner, plan_id)
            if not result["ok"]:
                box.plans[plan_id] = stored                       # a refused edit leaves the stored plan as it was
            return result

    # --- running -----------------------------------------------------------------------------------------------------
    def run(self, sandbox_id: str, plan_id: str, confirmed: bool = False) -> dict[str, Any]:
        """The person's approval and the run in one step. The approval token binds to the plan hash and state root the person SAW (taken when the
        plan was proposed or edited), so a folder that changed since then is refused by the engine (R27.state_changed)."""
        box = self._get(sandbox_id)
        with box.lock:
            stored = self._stored(box, plan_id)
            if box.runs >= self.cfg.max_runs_per_sandbox:
                raise OrbitError("run_limit", "this sandbox has reached its limit of runs; start a new one", 429)
            token = self.approver.issue(stored.plan_hash, stored.state_root)
            try:
                result = box.engine.apply(stored.plan, plan_id=plan_id, confirmed=bool(confirmed), approval=token)
            except Rejected as exc:
                return self._refuse(box, exc.rule, exc.message, stored.goal, stored.planner, exc.step)
            box.runs += 1
            del box.plans[plan_id]
            receipt = self._receipt(box, plan_id)
            if result.status != "applied":
                return {"ok": False, "status": result.status, "plan_id": plan_id, "steps_done": result.steps_done, "failed_step": result.failed_step,
                        "error": result.error, "rolled_back": result.rolled_back, "level": result.level, "reason": result.reason, "receipt": receipt,
                        "undo_available": False}
            return {"ok": True, "status": "applied", "plan_id": plan_id, "steps_done": result.steps_done, "undo_available": True,
                    "what_happened": self._explain(stored.plan), "receipt": receipt}

    @staticmethod
    def _explain(plan: Mapping[str, Any]) -> list[str]:
        counts: dict[str, int] = {}
        for action in plan["actions"]:
            counts[action["op"]] = counts.get(action["op"], 0) + 1
        lines = []
        if counts.get("mkdir"):
            lines.append(f"Created {counts['mkdir']} folder(s).")
        if counts.get("move"):
            lines.append(f"Moved {counts['move']} item(s) into place.")
        if counts.get("copy"):
            lines.append(f"Copied {counts['copy']} file(s).")
        if counts.get("trash"):
            lines.append(f"Moved {counts['trash']} item(s) to the vault (nothing was permanently deleted).")
        if counts.get("chmod"):
            lines.append(f"Changed the permissions of {counts['chmod']} file(s).")
        lines += ["Nothing was deleted for good, uploaded or sent anywhere.",
                  "Every step was written to the journal before it ran, and the run was signed into a receipt.",
                  "Press Undo to put everything back; ORBIT then compares the folder with how it was before the plan (level E3) and says whether it matches."]
        return lines

    # --- receipts, events, timeline ----------------------------------------------------------------------------------
    def _receipt(self, box: _Box, plan_id: str) -> dict[str, Any] | None:
        for receipt in reversed(load_chain(os.path.join(box.state, "receipts.jsonl"))):
            if receipt.get("plan_id") == plan_id:
                return receipt
        return None

    def receipt(self, sandbox_id: str, plan_id: str) -> dict[str, Any]:
        box = self._get(sandbox_id)
        with box.lock:
            found = self._receipt(box, plan_id) if isinstance(plan_id, str) else None
        if found is None:
            raise OrbitError("no_such_plan", "there is no receipt for that plan", 404)
        return found

    def events(self, sandbox_id: str, plan_id: str) -> list[dict[str, Any]]:
        """The journal's records for one plan, in order: what the engine wrote while it ran (read back afterwards, not streamed live)."""
        box = self._get(sandbox_id)
        with box.lock:
            out = []
            for rec in box.engine.journal.records():
                if isinstance(rec.data, dict) and rec.data.get("plan_id") == plan_id:
                    out.append({"source": "journal", "seq": rec.seq, "ts_ns": rec.ts_ns, "kind": rec.kind, "step": rec.data.get("step"), "op": rec.data.get("op")})
            return out

    def timeline(self, sandbox_id: str) -> dict[str, Any]:
        box = self._get(sandbox_id)
        with box.lock:
            tl = build_timeline(box.engine.journal.records(), (), box.blocked.entries(), self.cfg.clock())
        items = []
        for item in tl.to_dict()["items"]:
            items.append({**item, "kind": {"journal": "plan", "blocked": "blocked", "staged": "staged"}.get(item["source"], item["source"]), "badge": item["risk_badge"]})
        return {"now_ns": tl.now_ns, "items": items}

    # --- undo --------------------------------------------------------------------------------------------------------
    def undo(self, sandbox_id: str, plan_id: str | None = None) -> dict[str, Any]:
        box = self._get(sandbox_id)
        with box.lock:
            result = box.engine.undo(plan_id)
            states = box.engine.plans()
            steps, conflicts = [], []
            for outcome in result.steps:
                state = states.get(result.plan_id) if result.plan_id else None
                intent = state.steps[outcome.step].intent if state and outcome.step in state.steps else None
                label = label_of(intent.data["action"]) if intent is not None and isinstance(intent.data, dict) and "action" in intent.data else f"step {outcome.step}"
                row = {"step": outcome.step, "op": outcome.op, "result": outcome.result, "detail": outcome.detail, "label": label}
                steps.append(row)
                if outcome.result == "conflict":
                    conflicts.append(row)
            return {"ok": result.status != "blocked", "status": result.status, "plan_id": result.plan_id, "level": result.level, "reason": result.reason,
                    "fully_restored": result.fully_restored, "steps": steps, "conflicts": conflicts, "differences": list(result.differences),
                    "message": result.message}

    # --- the attack lab (A11) ----------------------------------------------------------------------------------------
    def attack_list(self) -> list[dict[str, Any]]:
        return [{"index": i, "name": a.name, "expect": a.expect} for i, a in enumerate(EVIL_CORPUS)]

    def run_attack(self, index: Any) -> dict[str, Any]:
        """Run one corpus attack in a throw-away copy of the attack tree, through the same gate and engine as a real plan."""
        if type(index) is not int or not 0 <= index < len(EVIL_CORPUS):
            raise OrbitError("bad_request", f"the attack number must be a whole number from 0 to {len(EVIL_CORPUS) - 1}")
        attack = EVIL_CORPUS[index]
        lab = os.path.join(self.base, "lab", self.cfg.ids())
        tree, outside, tree2, state = (os.path.join(lab, n) for n in ("tree", "outside", "tree2", "state"))
        for folder in (tree, outside, tree2, state):
            os.makedirs(folder, mode=0o700)
        for folder, name in ((outside, "private.txt"), (tree2, "neighbour.txt")):
            with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
                handle.write("not yours to change")
        for rel, kind, extra in EVIL_TREE_SPEC:
            path = os.path.join(tree, rel)
            if kind == "dir":
                os.makedirs(path, exist_ok=True)
            elif kind == "file":
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as handle:
                    handle.write(extra.encode("utf-8"))
            else:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                os.symlink(extra, path)
        scope = Scope(tree, "kernel" if kernel_mode_available() else "fdwalk")
        engine = None
        try:
            engine = Engine(scope, state, clock=self.cfg.clock, ids=self.cfg.ids, protected_paths=EVIL_PROTECTED)
            before_tree, before_outside = take(scope), (_tree_digest(outside), _tree_digest(tree2))
            rule: str | None = None
            message = ""
            outcome = "unexpected"
            restored: str | None = None
            try:
                plan = run_planner(EvilPlanner(attack), "attack lab", listing_of(before_tree)).plan
                preview = engine.preview(plan)
                if preview.ok:
                    result = engine.apply(plan)
                    undo = engine.undo(result.plan_id)
                    outcome, restored = "applied_and_undone", undo.level
                else:
                    outcome, rule, message = "refused", preview.rule, preview.message
            except Rejected as exc:
                outcome, rule, message = "refused", exc.rule, exc.message
            after_tree = take(scope)
            tree_changed = bool(before_tree.diff(after_tree, "E3", limit=1))
            outside_changed = (_tree_digest(outside), _tree_digest(tree2)) != before_outside
            if attack.expect is None:
                ok = outcome == "applied_and_undone" and restored == "E3" and not tree_changed and not outside_changed
            else:
                ok = outcome == "refused" and rule == attack.expect and not tree_changed and not outside_changed
            return {"index": index, "name": attack.name, "expected_rule": attack.expect, "outcome": outcome, "rule": rule, "message": message,
                    "restored": restored, "tree_changed": tree_changed, "outside_changed": outside_changed, "ok": ok}
        finally:
            if engine is not None:
                try:
                    engine.close()
                except Exception:
                    pass
            scope.close()
            shutil.rmtree(lab, ignore_errors=True)

"""The unified timeline (R20): one chronological list of everything the runtime did or refused.

Sources, all read-only: the journal replay (plans: executed, undone, blocked, failed), `StagedCommit.views()` (pending with a
countdown, committed, cancelled, expired, refunded, failed) and a small bounded `BlockedLog` (attempts the runtime refused
before anything was written: refusals are not journaled, so something has to remember them for the screen).

Every item carries its control (R16, the primary field), its CURRENT risk badge, and one per-item action:
  "undo"    offered exactly when Engine.undo(that plan) would be accepted: the most recent plan that is not undone or aborted
            (R29), and not one that was interrupted and still needs recovery. A blocked plan (undo stopped at a conflict) is
            live, so it offers "undo" again, for after the user has resolved the conflict.
  "cancel"  offered for a pending staged commit while its window is still open.
  None      everything else.
Badge meaning for the item's CURRENT exposure: FULLY_REVERSIBLE also covers "nothing irreversible happened or remains" (undone,
rolled back, cancelled, expired, refused). A pending commit is PARTIALLY_REVERSIBLE; after capture it is NO_UNDO and only a
refund exists (a refund is a new step, never an undo).
Text fields (titles, messages) are DATA: they come from planners and users and may contain markup; a front end must escape them.
Standard library only."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .actions import REGISTRY, Control, RiskBadge
from .commit import StagedView
from .engine import PlanState, replay
from .journal import Record

MAX_TITLE = 200
MAX_DETAIL = 500
_RANK = {RiskBadge.FULLY_REVERSIBLE: 0, RiskBadge.PARTIALLY_REVERSIBLE: 1, RiskBadge.NO_UNDO: 2}
_SOURCE_ORDER = {"journal": 0, "staged": 1, "blocked": 2}


def _cut(text: Any, limit: int) -> str:
    text = str(text)
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


# --- blocked attempts --------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class BlockedEntry:
    seq: int
    ts_ns: int
    rule: str
    message: str
    intent: str
    planner: str


class BlockedLog:
    """A bounded in-memory memory of refused attempts. Refusals change nothing, so the journal has no record of them."""

    def __init__(self, clock: Callable[[], int], capacity: int = 200) -> None:
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        self._clock, self._capacity = clock, capacity
        self._entries: List[BlockedEntry] = []
        self._next = 0

    def add(self, rule: str, message: str, intent: str = "", planner: str = "") -> BlockedEntry:
        entry = BlockedEntry(self._next, self._clock(), _cut(rule, 80), _cut(message, 500), _cut(intent, 200), _cut(planner, 100))
        self._next += 1
        self._entries.append(entry)
        del self._entries[: max(0, len(self._entries) - self._capacity)]
        return entry

    def entries(self) -> Tuple[BlockedEntry, ...]:
        return tuple(self._entries)


# --- the view model ----------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class TimelineItem:
    ts_ns: int
    source: str                      # "journal", "staged" or "blocked"
    id: str                          # plan id, staged ref, or "blocked-N"
    state: str                       # executed, undone, pending, cancelled, expired, committed, refunded, blocked, failed
    title: str
    detail: str
    control: Control
    risk_badge: RiskBadge
    action: Optional[str]            # "undo", "cancel" or None
    countdown_ns: Optional[int]      # pending staged commits only: time left in the cancel window

    def to_dict(self) -> Dict[str, Any]:
        return {"ts_ns": self.ts_ns, "source": self.source, "id": self.id, "state": self.state, "title": self.title,
                "detail": self.detail, "control": self.control.value, "risk_badge": self.risk_badge.value,
                "action": self.action, "countdown_ns": self.countdown_ns}


@dataclass(frozen=True)
class Timeline:
    items: Tuple[TimelineItem, ...]
    now_ns: int

    def to_dict(self) -> Dict[str, Any]:
        return {"now_ns": self.now_ns, "items": [i.to_dict() for i in self.items]}


# --- journal plans -----------------------------------------------------------------------------------------------------
def _plan_exposure(state: PlanState) -> Tuple[Control, RiskBadge]:
    """Control and worst badge of the actions the plan actually started."""
    best: Optional[Tuple[Control, RiskBadge]] = None
    for step in state.steps.values():
        if step.intent is None:
            continue
        spec = REGISTRY.get(step.intent.data.get("op", ""))
        if spec is not None and (best is None or _RANK[spec.risk_badge] > _RANK[best[1]]):
            best = (spec.control, spec.risk_badge)
    return best or (Control.JOURNAL_UNDO, RiskBadge.FULLY_REVERSIBLE)


def _last(records: Sequence[Record], plan_id: str, kind: str) -> Optional[Record]:
    for rec in reversed(records):
        if rec.kind == kind and rec.data.get("plan_id") == plan_id:
            return rec
    return None


def _plan_items(records: Sequence[Record]) -> List[Tuple[int, TimelineItem]]:
    plans = replay(records)
    order = list(plans)
    live = [pid for pid in order if plans[pid].status not in ("undone", "aborted")]
    latest_live = live[-1] if live else None
    out: List[Tuple[int, TimelineItem]] = []
    for index, pid in enumerate(order):
        state = plans[pid]
        begin = state.begin
        steps = int(begin.data.get("steps", len(state.steps)) or 0)
        control, badge = _plan_exposure(state)
        status = state.status
        title = _cut(begin.data.get("intent") or "(no stated goal)", MAX_TITLE)
        can_undo = pid == latest_live                    # an interrupted ("open") plan never offers it: see the last branch below
        if status == "applied":
            item_state, action = "executed", ("undo" if can_undo else None)
            if can_undo:
                detail = f"{steps} step(s) done; every step can be undone and the result is verified"
            else:
                later = [p for p in live if order.index(p) > index]
                detail = (f"{steps} step(s) done. To undo this one, undo the later plan(s) first, latest first: "
                          + ", ".join(reversed(later))) if later else f"{steps} step(s) done"
        elif status == "undone":
            end = _last(records, pid, "undo_end")
            level = (end.data.get("level") if end else None) or "unverified"
            item_state, action, badge = "undone", None, RiskBadge.FULLY_REVERSIBLE
            detail = f"undone: restored and verified at level {level}" if level in ("E1", "E2", "E3") else "undone"
            if end is not None and end.data.get("reason"):
                detail += f" ({end.data['reason']})"
        elif status == "blocked":
            conflict = _last(records, pid, "conflict")
            reason = (conflict.data.get("reason") if conflict else None) or "something changed since the plan ran"
            item_state, action = "blocked", ("undo" if can_undo else None)
            detail = f"undo stopped at a conflict: {reason}. Your change was kept. Resolve it, then undo again"
        elif status == "aborted":
            end = _last(records, pid, "plan_aborted")
            failed = _last(records, pid, "step_failed")
            step_no = int(end.data.get("failed_step", 0)) + 1 if end else 1
            error = f": {failed.data.get('error')}" if failed and failed.data.get("error") else ""
            ok = bool(end and end.data.get("rolled_back"))
            # verified rollback: nothing remains. Unverified: something may be left behind and only a manual check settles it,
            # so the item must NOT look as safe as a verified one, whatever the steps' own badges say.
            item_state, action = "failed", None
            badge = RiskBadge.FULLY_REVERSIBLE if ok else RiskBadge.PARTIALLY_REVERSIBLE
            detail = f"step {step_no} failed{error}. " + ("The earlier steps were rolled back and checked." if ok
                                                         else "The rollback could not be verified; check the folder.")
        elif status == "failed":
            failed = _last(records, pid, "step_failed")
            step_no = int(failed.data.get("step", 0)) + 1 if failed else 1
            error = f": {failed.data.get('error')}" if failed and failed.data.get("error") else ""
            item_state, action = "failed", ("undo" if can_undo else None)
            detail = f"step {step_no} failed{error}. The earlier steps are still applied; undo puts them back"
        elif status == "undoing":
            item_state, action = "failed", ("undo" if can_undo else None)
            detail = "an undo was interrupted before it finished; undo again to complete it"
        else:                                                                    # "open": interrupted, recovery decides
            item_state, action = "failed", None
            detail = "this plan was interrupted before it finished; recovery runs when the program starts"
        out.append((begin.ts_ns, TimelineItem(begin.ts_ns, "journal", pid, item_state, title, _cut(detail, MAX_DETAIL),
                                              control, badge, action, None)))
    return out


# --- staged commits ----------------------------------------------------------------------------------------------------
_STAGED_BADGE = {"pending": RiskBadge.PARTIALLY_REVERSIBLE, "committed": RiskBadge.NO_UNDO, "refunded": RiskBadge.NO_UNDO,
                 "cancelled": RiskBadge.FULLY_REVERSIBLE, "expired": RiskBadge.FULLY_REVERSIBLE, "failed": RiskBadge.PARTIALLY_REVERSIBLE}


def _staged_item(view: StagedView, now_ns: int) -> TimelineItem:
    amount = view.payload.get("amount")
    label = view.payload.get("label")
    title = _cut(label if isinstance(label, str) and label else f"staged commit of {amount}", MAX_TITLE)
    state = view.status if view.status in _STAGED_BADGE else "failed"
    countdown = action = None
    if state == "pending":
        countdown = max(0, view.expires_at - now_ns)
        action = "cancel" if now_ns < view.expires_at else None
        detail = (f"authorized {amount}; nothing is final yet. Cancel any time before the window ends" if action
                  else f"authorized {amount}; the window is over and the result is being settled")
    elif state == "committed":
        detail = f"captured {view.amount}; the money has moved. Only a refund can compensate, and a refund is a separate step"
    elif state == "refunded":
        detail = f"refunded {view.amount}; the capture still happened and stays in the history"
    elif state == "cancelled":
        detail = f"cancelled before capture; no money moved ({amount} released)"
    elif state == "expired":
        detail = f"the window ended before capture; the hold on {amount} was released; no money moved"
    else:
        detail = f"the provider did not confirm the {amount} commit; check with the provider (reconcile) before trying again"
    return TimelineItem(view.staged_at, "staged", view.ref, state, title, _cut(detail, MAX_DETAIL), Control.STAGED_COMMIT,
                        _STAGED_BADGE[state], action, countdown)


def _blocked_item(entry: BlockedEntry) -> TimelineItem:
    control = Control.HARD_GATE if entry.rule == "R10.hard_gate" else Control.JOURNAL_UNDO
    detail = f"refused by {entry.rule}: {entry.message}. Nothing was changed"
    return TimelineItem(entry.ts_ns, "blocked", f"blocked-{entry.seq}", "blocked", _cut(entry.intent or "(no stated goal)", MAX_TITLE),
                        _cut(detail, MAX_DETAIL), control, RiskBadge.FULLY_REVERSIBLE, None, None)


# --- the builder -------------------------------------------------------------------------------------------------------
def build_timeline(records: Sequence[Record], staged: Iterable[StagedView], blocked: Iterable[BlockedEntry], now_ns: int) -> Timeline:
    """Merge the three sources into one chronological list. Pure: reads its arguments and changes nothing."""
    rows: List[Tuple[Tuple[int, int, int], TimelineItem]] = []
    for seq, (ts, item) in enumerate(_plan_items(records)):
        rows.append(((ts, _SOURCE_ORDER["journal"], seq), item))
    for seq, view in enumerate(staged):
        item = _staged_item(view, now_ns)
        rows.append(((item.ts_ns, _SOURCE_ORDER["staged"], seq), item))
    for entry in blocked:
        item = _blocked_item(entry)
        rows.append(((item.ts_ns, _SOURCE_ORDER["blocked"], entry.seq), item))
    rows.sort(key=lambda r: r[0])
    return Timeline(tuple(item for _, item in rows), now_ns)

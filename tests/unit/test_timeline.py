"""T14: the unified timeline (R20).

One chronological list mixing executed, undone, pending (with a countdown), cancelled, expired, blocked, failed and refunded
items. Each item has its control, its CURRENT risk badge (R16) and one per-item action (undo, cancel or none). The journal of
the real engine and the real StagedCommit are the sources, so the timeline cannot disagree with what the engine will accept:
an "undo" action is offered exactly when Engine.undo(that plan) would be accepted (R29: only the most recent live plan)."""
import itertools

import pytest

from bones.actions import Control, RiskBadge
from bones.clock import FakeClock
from bones.commit import CANCELLED, COMMITTED, EXPIRED, PENDING, REFUNDED, StagedCommit
from bones.engine import Engine
from bones.errors import Conflict, Rejected
from bones.scope import Scope
from bones.timeline import BlockedLog, Timeline, build_timeline

from tests.unit.test_staged_commit import FakeProvider, WINDOW_NS


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    for name in ("a.txt", "b.txt", "c.txt"):
        (root / name).write_text(name)
    (tmp_path / "state").mkdir()
    clock = FakeClock(10**18)
    ids = iter(f"{i:032x}" for i in itertools.count(1)).__next__

    def tick(engine_clock=clock):
        engine_clock.advance(1000)
        return engine_clock()

    engine = Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"), clock=lambda: tick(), ids=ids)
    provider = FakeProvider(clock)
    staged = StagedCommit(provider, clock=clock)
    return root, clock, engine, staged, BlockedLog(clock=clock)


def tl(engine, staged, blocked, clock):
    return build_timeline(engine.journal.records(), staged.views(), blocked.entries(), now_ns=clock())


def mv(src, dst):
    return {"op": "move", "src": src, "dst": dst}


def kinds(items):
    return [i.state for i in items]


# --- journal plans ---------------------------------------------------------------------------------------------------
def test_an_empty_world_has_an_empty_timeline(world):
    root, clock, engine, staged, blocked = world
    assert tl(engine, staged, blocked, clock).items == ()


def test_an_applied_plan_is_one_executed_item_with_control_badge_and_undo(world):
    root, clock, engine, staged, blocked = world
    result = engine.apply({"actions": [mv("a.txt", "a2.txt")], "intent": "rename a"})
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.state == "executed" and item.source == "journal" and item.id == result.plan_id
    assert item.control == Control.JOURNAL_UNDO and item.risk_badge == RiskBadge.FULLY_REVERSIBLE
    assert item.action == "undo" and item.countdown_ns is None
    assert item.title == "rename a" and "1 step" in item.detail


def test_after_undo_the_item_is_undone_with_no_action(world):
    root, clock, engine, staged, blocked = world
    result = engine.apply({"actions": [mv("a.txt", "a2.txt")]})
    engine.undo(result.plan_id)
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.state == "undone" and item.action is None
    assert "restored" in item.detail.lower()


def test_only_the_latest_live_plan_offers_undo_exactly_like_the_engine_accepts_it(world):
    root, clock, engine, staged, blocked = world
    first = engine.apply({"actions": [mv("a.txt", "a2.txt")]})
    second = engine.apply({"actions": [mv("b.txt", "b2.txt")]})
    items = {i.id: i for i in tl(engine, staged, blocked, clock).items}
    assert items[first.plan_id].action is None and items[second.plan_id].action == "undo"
    assert "undo" in items[first.plan_id].detail.lower() and second.plan_id in items[first.plan_id].detail   # says which comes first
    with pytest.raises(Rejected) as err:
        engine.undo(first.plan_id)                     # the engine agrees with the timeline
    assert err.value.rule == "R29.not_latest"
    engine.undo(second.plan_id)
    items = {i.id: i for i in tl(engine, staged, blocked, clock).items}
    assert items[second.plan_id].state == "undone" and items[first.plan_id].action == "undo"
    assert engine.undo(first.plan_id).fully_restored


def test_a_blocked_undo_is_shown_as_blocked_with_the_reason(world):
    root, clock, engine, staged, blocked = world
    result = engine.apply({"actions": [mv("a.txt", "a2.txt")]})
    (root / "a2.txt").write_text("the user edited this")
    undo = engine.undo(result.plan_id)
    assert undo.status == "blocked"
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.state == "blocked" and item.source == "journal"
    assert "conflict" in item.detail.lower() and "kept" in item.detail.lower()          # says why, and that the user's change is safe
    # the engine accepts another undo of a blocked plan (it counts as live), so the timeline offers it, for after the user resolves it
    assert item.action == "undo"
    (root / "a2.txt").write_text("a.txt")                                               # the user puts the content back
    assert engine.undo(result.plan_id).status in ("undone", "blocked")                  # and the engine really does take the retry


def test_a_plan_that_failed_and_rolled_back_is_shown_as_failed(world):
    root, clock, engine, staged, blocked = world
    (root / "keep.txt").write_text("k")
    original = engine._effect
    calls = []

    def flaky(action, prepared):
        calls.append(prepared["step"])
        if prepared["step"] == 1:
            raise OSError(5, "injected disk error")
        return original(action, prepared)

    engine._effect = flaky
    result = engine.apply({"actions": [mv("a.txt", "a2.txt"), mv("b.txt", "b2.txt")]})
    assert result.status in ("aborted", "failed")
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.state == "failed" and item.action is None
    assert "step 2" in item.detail or "injected" in item.detail


def test_plan_badge_is_the_worst_badge_of_its_actions_and_the_controls_are_all_listed(world):
    root, clock, engine, staged, blocked = world
    engine.apply({"actions": [{"op": "mkdir", "path": "d"}, mv("a.txt", "d/a.txt"), {"op": "chmod", "path": "b.txt", "mode": "0600"}]})
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.risk_badge == RiskBadge.FULLY_REVERSIBLE and item.control == Control.JOURNAL_UNDO


# --- staged commits --------------------------------------------------------------------------------------------------
def test_a_pending_commit_has_a_countdown_a_cancel_action_and_the_partial_badge(world):
    root, clock, engine, staged, blocked = world
    ref, expires = staged.stage({"amount": 500, "payee": "alice"}, "k1")
    clock.advance(10 * 10**9)
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.state == "pending" and item.source == "staged" and item.id == ref
    assert item.control == Control.STAGED_COMMIT and item.risk_badge == RiskBadge.PARTIALLY_REVERSIBLE
    assert item.action == "cancel" and item.countdown_ns == expires - clock()
    assert item.countdown_ns == WINDOW_NS - 10 * 10**9


def test_the_countdown_reaches_zero_at_the_deadline_and_the_cancel_action_goes_with_it(world):
    root, clock, engine, staged, blocked = world
    ref, expires = staged.stage({"amount": 5}, "k1")
    clock.set(expires - 1)
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.countdown_ns == 1 and item.action == "cancel"
    clock.set(expires)
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.countdown_ns == 0 and item.action is None and item.state == "pending"       # the window is over; the next check expires it
    staged.check_expiry(ref)
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.state == "expired" and item.countdown_ns is None and item.risk_badge == RiskBadge.FULLY_REVERSIBLE


def test_a_committed_payment_is_no_undo_with_no_action_and_a_refund_is_a_new_state(world):
    root, clock, engine, staged, blocked = world
    ref, _ = staged.stage({"amount": 70}, "k1")
    staged.commit(ref, 70)
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.state == "committed" and item.risk_badge == RiskBadge.NO_UNDO and item.action is None
    assert "refund" in item.detail.lower() and "undo" not in item.detail.lower().replace("no undo", "")
    staged.refund(ref, 70)
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.state == "refunded" and item.risk_badge == RiskBadge.NO_UNDO and item.action is None


def test_a_cancelled_payment_moved_no_money_and_says_so(world):
    root, clock, engine, staged, blocked = world
    ref, _ = staged.stage({"amount": 70}, "k1")
    staged.cancel(ref)
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.state == "cancelled" and item.action is None and item.risk_badge == RiskBadge.FULLY_REVERSIBLE
    assert "no money" in item.detail.lower()


def test_a_failed_provider_commit_is_failed_and_needs_checking(world):
    root, clock, engine, staged, blocked = world
    ref, _ = staged.stage({"amount": 70}, "k1")
    staged._provider.staged[ref]["status"] = CANCELLED          # the provider lost track behind our back
    staged.commit(ref, 70)
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.state == "failed" and item.action is None and item.risk_badge == RiskBadge.PARTIALLY_REVERSIBLE
    assert "check" in item.detail.lower() or "reconcile" in item.detail.lower()


# --- blocked attempts ------------------------------------------------------------------------------------------------
def test_a_refused_plan_is_a_blocked_item_naming_the_rule_and_nothing_was_changed(world):
    root, clock, engine, staged, blocked = world
    with pytest.raises(Rejected) as err:
        engine.apply({"actions": [{"op": "run", "command": "rm -rf /"}], "intent": "clean up", "planner": "evil"})
    blocked.add(err.value.rule, err.value.message, intent="clean up", planner="evil")
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.state == "blocked" and item.source == "blocked"
    assert item.control == Control.HARD_GATE and item.risk_badge == RiskBadge.FULLY_REVERSIBLE and item.action is None
    assert "R10.hard_gate" in item.detail and "nothing was changed" in item.detail.lower()
    assert item.title == "clean up"


def test_other_refusals_get_the_journal_undo_control_unless_they_are_hard_gates(world):
    root, clock, engine, staged, blocked = world
    blocked.add("R2.escapes_scope", "a path leaves the scope", intent="x", planner="p")
    blocked.add("R10.hard_gate", "shell", intent="y", planner="p")
    items = tl(engine, staged, blocked, clock).items
    assert [i.control for i in items] == [Control.JOURNAL_UNDO, Control.HARD_GATE]


def test_the_blocked_log_is_bounded_and_keeps_the_newest(world):
    root, clock, engine, staged, blocked = world
    small = BlockedLog(clock=clock, capacity=5)
    for i in range(12):
        clock.advance(1)
        small.add("R2.escapes_scope", f"m{i}", intent=f"i{i}", planner="p")
    entries = small.entries()
    assert len(entries) == 5 and [e.intent for e in entries] == ["i7", "i8", "i9", "i10", "i11"]


def test_the_blocked_log_truncates_hostile_text(world):
    root, clock, engine, staged, blocked = world
    blocked.add("R1.bad_field", "x" * 100000, intent="y" * 100000, planner="p" * 100000)
    (e,) = blocked.entries()
    assert len(e.message) <= 500 and len(e.intent) <= 200 and len(e.planner) <= 100


# --- ordering and shape ----------------------------------------------------------------------------------------------
def test_everything_is_in_one_chronological_list(world):
    root, clock, engine, staged, blocked = world
    engine.apply({"actions": [mv("a.txt", "a2.txt")], "intent": "first"})
    clock.advance(10**9)
    staged.stage({"amount": 9}, "k1")
    clock.advance(10**9)
    blocked.add("R10.hard_gate", "shell", intent="third", planner="p")
    clock.advance(10**9)
    engine.apply({"actions": [mv("b.txt", "b2.txt")], "intent": "fourth"})
    items = tl(engine, staged, blocked, clock).items
    assert [i.source for i in items] == ["journal", "staged", "blocked", "journal"]
    assert [i.ts_ns for i in items] == sorted(i.ts_ns for i in items)


def test_items_with_the_same_time_keep_a_stable_order(world):
    root, clock, engine, staged, blocked = world
    for i in range(3):
        blocked.add("R2.escapes_scope", f"m{i}", intent=f"i{i}", planner="p")      # same clock reading for all three
    a = [i.title for i in tl(engine, staged, blocked, clock).items]
    b = [i.title for i in tl(engine, staged, blocked, clock).items]
    assert a == b == ["i0", "i1", "i2"]


def test_every_item_has_a_control_a_badge_and_a_known_action_and_state(world):
    root, clock, engine, staged, blocked = world
    r = engine.apply({"actions": [mv("a.txt", "a2.txt")]})
    engine.undo(r.plan_id)
    ref, _ = staged.stage({"amount": 1}, "k1")
    staged.commit(ref, 1)
    ref2, _ = staged.stage({"amount": 1}, "k2")
    blocked.add("R10.hard_gate", "m", intent="i", planner="p")
    for item in tl(engine, staged, blocked, clock).items:
        assert isinstance(item.control, Control) and isinstance(item.risk_badge, RiskBadge)
        assert item.action in (None, "undo", "cancel")
        assert item.state in ("executed", "undone", "pending", "cancelled", "expired", "committed", "refunded", "blocked", "failed")
        assert item.source in ("journal", "staged", "blocked") and item.title and item.detail


def test_the_timeline_is_a_plain_data_view_that_serialises_to_json(world):
    import json
    root, clock, engine, staged, blocked = world
    engine.apply({"actions": [mv("a.txt", "a2.txt")]})
    staged.stage({"amount": 1}, "k1")
    blocked.add("R10.hard_gate", "m", intent="i", planner="p")
    data = tl(engine, staged, blocked, clock).to_dict()
    text = json.dumps(data)
    assert json.loads(text)["items"][0]["control"] == "JOURNAL_UNDO"
    assert data["now_ns"] == clock()


def test_a_hostile_title_is_shortened_and_kept_as_data(world):
    root, clock, engine, staged, blocked = world
    engine.apply({"actions": [mv("a.txt", "a2.txt")], "intent": "<script>alert(1)</script>" + "z" * 900})   # long but legal (the engine caps intent at 1000)
    (item,) = tl(engine, staged, blocked, clock).items
    assert len(item.title) <= 200 and item.title.startswith("<script>")      # data, not markup: the front end must escape it


def test_building_the_timeline_does_not_change_anything(world):
    root, clock, engine, staged, blocked = world
    engine.apply({"actions": [mv("a.txt", "a2.txt")]})
    staged.stage({"amount": 1}, "k1")
    before_journal, before_views = engine.journal.records(), staged.views()
    for _ in range(3):
        tl(engine, staged, blocked, clock)
    assert engine.journal.records() == before_journal and staged.views() == before_views


# --- the gaps the mutation check found ---------------------------------------------------------------------------------
def test_an_interrupted_plan_offers_no_undo_because_the_engine_would_refuse_it(world):
    from bones.errors import Crash
    root, clock, engine, staged, blocked = world

    def dies(action, prepared):
        raise Crash("power cut")

    engine._effect = dies
    with pytest.raises(Crash):
        engine.apply({"actions": [mv("a.txt", "a2.txt")], "intent": "interrupted"})
    (item,) = tl(engine, staged, blocked, clock).items
    assert item.state == "failed" and item.action is None
    assert "interrupted" in item.detail.lower()
    with pytest.raises(Conflict):                                   # and the engine agrees: it refuses until recovery
        engine.undo(item.id)


def test_a_failed_plan_with_rollback_switched_off_is_failed_and_offers_undo_of_the_earlier_steps(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    (root / "a.txt").write_text("a")
    (root / "b.txt").write_text("b")
    (tmp_path / "state").mkdir()
    clock = FakeClock(10**18)
    engine = Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"), clock=lambda: clock.advance(10), rollback_on_failure=False,
                    ids=iter(f"{i:032x}" for i in itertools.count(1)).__next__)
    original = engine._effect

    def flaky(action, prepared):
        if prepared["step"] == 1:
            raise OSError(5, "injected disk error")
        return original(action, prepared)

    engine._effect = flaky
    assert engine.apply({"actions": [mv("a.txt", "a2.txt"), mv("b.txt", "b2.txt")]}).status == "failed"
    (item,) = build_timeline(engine.journal.records(), (), (), now_ns=clock()).items
    assert item.state == "failed" and item.action == "undo"
    assert "step 2" in item.detail and "still applied" in item.detail
    assert engine.undo(item.id).fully_restored                      # the offered undo really works


def test_a_refund_is_never_described_as_an_undo(world):
    root, clock, engine, staged, blocked = world
    ref, _ = staged.stage({"amount": 70}, "k1")
    staged.commit(ref, 70)
    staged.refund(ref, 70)
    (item,) = tl(engine, staged, blocked, clock).items
    assert "undo" not in item.detail.lower() and "undone" not in item.detail.lower() and "refund" in item.detail.lower()


def test_items_with_exactly_the_same_time_come_out_journal_then_staged_then_blocked(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    (root / "a.txt").write_text("a")
    (tmp_path / "state").mkdir()
    frozen = FakeClock(5_000)
    engine = Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"), clock=frozen, ids=iter(f"{i:032x}" for i in itertools.count(1)).__next__)
    staged = StagedCommit(FakeProvider(frozen), clock=frozen)
    blocked = BlockedLog(clock=frozen)
    blocked.add("R10.hard_gate", "m", intent="third", planner="p")       # added FIRST on purpose: order must not follow insertion
    staged.stage({"amount": 1}, "k1")
    engine.apply({"actions": [mv("a.txt", "a2.txt")], "intent": "first"})
    items = build_timeline(engine.journal.records(), staged.views(), blocked.entries(), now_ns=frozen()).items
    assert {i.ts_ns for i in items} == {5_000}
    assert [i.source for i in items] == ["journal", "staged", "blocked"]


def _rec(seq, kind, **data):
    from bones.journal import Record
    return Record(seq=seq, ts_ns=1_000 + seq, scope_mode="fdwalk", rename_mode="atomic", kind=kind, data=data, prev="0" * 64, hash="0" * 64)


def _aborted_journal(rolled_back):
    return [
        _rec(0, "plan_begin", plan_id="p1", intent="two moves", planner="x", steps=2),
        _rec(1, "intent", plan_id="p1", step=0, op="move"), _rec(2, "done", plan_id="p1", step=0),
        _rec(3, "intent", plan_id="p1", step=1, op="move"),
        _rec(4, "step_failed", plan_id="p1", step=1, error="disk full"),
        _rec(5, "plan_aborted", plan_id="p1", failed_step=1, rolled_back=rolled_back, level="E3" if rolled_back else "E2", reason="x"),
    ]


def test_an_aborted_plan_whose_rollback_was_verified_says_so(world):
    root, clock, engine, staged, blocked = world
    (item,) = build_timeline(_aborted_journal(True), (), (), now_ns=0).items
    assert item.state == "failed" and item.action is None and item.risk_badge == RiskBadge.FULLY_REVERSIBLE
    assert "rolled back and checked" in item.detail and "disk full" in item.detail and "step 2" in item.detail


def test_an_aborted_plan_whose_rollback_could_not_be_verified_never_claims_to_be_safe(world):
    root, clock, engine, staged, blocked = world
    (item,) = build_timeline(_aborted_journal(False), (), (), now_ns=0).items
    assert item.state == "failed" and item.action is None
    assert item.risk_badge != RiskBadge.FULLY_REVERSIBLE                 # the exposure is NOT zero: something may be left behind
    assert "could not be verified" in item.detail and "check the folder" in item.detail
    assert "rolled back and checked" not in item.detail

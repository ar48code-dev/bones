"""R20 as a property: over random sequences of REAL operations, the timeline never disagrees with the engine or the staged commits.

For any sequence of applies, undos, refused plans, stagings, captures, cancels, refunds and clock ticks:
  * the list is chronological and has exactly one item per plan, per staged commit and per refusal;
  * "undo" is offered on an item exactly when Engine.undo(that plan id) would be accepted, and on at most one item;
  * "cancel" is offered exactly when StagedCommit.cancel would succeed (pending and inside the window);
  * a pending item's countdown equals the time left to its deadline; no other item has a countdown;
  * the badge of every item follows R16: pending is PARTIALLY_REVERSIBLE, committed and refunded are NO_UNDO;
  * building the timeline changes nothing."""
import itertools
import tempfile
from pathlib import Path

from hypothesis import given, settings, strategies as st

from bones.actions import RiskBadge
from bones.clock import FakeClock
from bones.commit import StagedCommit
from bones.engine import Engine
from bones.errors import Conflict, Rejected
from bones.scope import Scope
from bones.timeline import BlockedLog, build_timeline
from tests.unit.test_staged_commit import FakeProvider

OPS = st.one_of(
    st.tuples(st.just("apply"), st.integers(0, 3)),
    st.tuples(st.just("undo_latest"), st.just(0)),
    st.tuples(st.just("undo_old"), st.integers(0, 5)),
    st.tuples(st.just("refuse"), st.integers(0, 2)),
    st.tuples(st.just("stage"), st.integers(1, 500)),
    st.tuples(st.just("commit"), st.integers(0, 5)),
    st.tuples(st.just("cancel"), st.integers(0, 5)),
    st.tuples(st.just("refund"), st.integers(0, 5)),
    st.tuples(st.just("expire"), st.integers(0, 5)),
    st.tuples(st.just("tick"), st.sampled_from([1, 10**9, 30 * 10**9, 59 * 10**9, 60 * 10**9, 61 * 10**9, 5 * 60 * 10**9])),
    st.tuples(st.just("user_edit"), st.integers(0, 5)),              # the user changes a moved file: the next undo meets a conflict
)
REFUSALS = (
    {"actions": [{"op": "run", "command": "x"}]},
    {"actions": [{"op": "trash", "path": "../outside"}]},
    {"actions": [{"op": "move", "src": "ghost", "dst": "x"}]},
)


def check(ops):
    with tempfile.TemporaryDirectory(prefix="bones-tl-") as tmp:
        base = Path(tmp).resolve()
        root = base / "tree"
        root.mkdir()
        (base / "state").mkdir()
        for i in range(4):
            (root / f"f{i}.txt").write_text(str(i))
        clock = FakeClock(10**18)

        def engine_clock():
            clock.advance(10)
            return clock()

        engine = Engine(Scope(str(root), "fdwalk"), str(base / "state"), clock=engine_clock, ids=iter(f"{i:032x}" for i in itertools.count(1)).__next__)
        staged = StagedCommit(FakeProvider(clock), clock=clock)
        blocked = BlockedLog(clock=clock)
        n_applied = n_refusals = 0
        refs: list = []
        plan_ids: list = []
        used = itertools.count()

        for name, arg in ops:
            if name == "apply":
                src = f"f{arg}.txt"
                src = src if (root / src).exists() else None
                if src:
                    r = engine.apply({"actions": [{"op": "move", "src": src, "dst": f"m{next(used)}_{src}"}], "intent": f"move {src}"})
                    plan_ids.append(r.plan_id)
                    n_applied += 1
            elif name == "undo_latest":
                try:
                    engine.undo()
                except (Rejected, Conflict):
                    pass
            elif name == "undo_old" and plan_ids:
                try:
                    engine.undo(plan_ids[arg % len(plan_ids)])
                except (Rejected, Conflict):
                    pass
            elif name == "refuse":
                try:
                    engine.apply(REFUSALS[arg])
                except Rejected as exc:
                    blocked.add(exc.rule, exc.message, intent="refused", planner="evil")
                    n_refusals += 1
            elif name == "stage":
                refs.append(staged.stage({"amount": arg}, f"k{len(refs)}")[0])
            elif refs and name == "commit":
                staged.commit(refs[arg % len(refs)], 1)
            elif refs and name == "cancel":
                staged.cancel(refs[arg % len(refs)])
            elif refs and name == "refund":
                staged.refund(refs[arg % len(refs)], 1)
            elif refs and name == "expire":
                staged.check_expiry(refs[arg % len(refs)])
            elif name == "tick":
                clock.advance(arg)
            elif name == "user_edit":
                moved = sorted(p for p in root.iterdir() if p.name.startswith("m") and p.is_file())
                if moved:
                    moved[arg % len(moved)].write_text("edited by the user " + str(arg))

        records, views, entries = engine.journal.records(), staged.views(), blocked.entries()
        timeline = build_timeline(records, views, entries, now_ns=clock())
        assert engine.journal.records() == records and staged.views() == views     # building changed nothing

        items = timeline.items
        assert [i.ts_ns for i in items] == sorted(i.ts_ns for i in items)           # chronological
        assert sum(i.source == "journal" for i in items) == len(engine.plans())
        assert sum(i.source == "staged" for i in items) == len(views)
        assert sum(i.source == "blocked" for i in items) == n_refusals

        undo_items = [i for i in items if i.action == "undo"]
        assert len(undo_items) <= 1
        for item in items:
            if item.source == "journal":
                states = engine.plans()
                latest = [pid for pid in states if states[pid].status not in ("undone", "aborted")]
                engine_accepts = bool(latest) and latest[-1] == item.id and states[item.id].status != "open"
                assert (item.action == "undo") == engine_accepts, (item, latest)
            elif item.source == "staged":
                view = next(v for v in views if v.ref == item.id)
                cancel_ok = view.status == "pending" and clock() < view.expires_at
                assert (item.action == "cancel") == cancel_ok
                assert (item.countdown_ns is not None) == (view.status == "pending")
                if view.status == "pending":
                    assert item.countdown_ns == max(0, view.expires_at - clock())
                assert item.risk_badge == {"pending": RiskBadge.PARTIALLY_REVERSIBLE, "committed": RiskBadge.NO_UNDO,
                                           "refunded": RiskBadge.NO_UNDO}.get(view.status, item.risk_badge)
            else:
                assert item.action is None and item.countdown_ns is None and item.state == "blocked"
        return {(i.source, i.state, i.action) for i in items}


@settings(max_examples=150)
@given(ops=st.lists(OPS, max_size=24))
def test_the_timeline_never_disagrees_with_the_engine_or_the_staged_commits(ops):
    check(ops)


# A fixed opening that walks through the states random sequences rarely reach (two live plans, an expired commit, a refund,
# a cancelled one, a pending one past its deadline), followed by random operations on top of it.
OPENING = [
    ("apply", 0), ("apply", 1),                                  # two live plans: only the later one may offer undo
    ("stage", 100), ("commit", 0), ("refund", 0),                # refunded
    ("stage", 50), ("tick", 61 * 10**9), ("expire", 1),          # expired
    ("stage", 70), ("cancel", 2),                                # cancelled
    ("stage", 80), ("tick", 61 * 10**9),                         # pending, window over, not yet settled
    ("refuse", 0), ("refuse", 1),
]


@settings(max_examples=100)
@given(tail=st.lists(OPS, max_size=12))
def test_the_same_holds_after_a_rich_fixed_opening(tail):
    check(OPENING + tail)


def test_the_fixed_opening_really_reaches_the_rare_states():
    """Guards the property above: if the opening stops reaching these states, the property would silently become weaker."""
    seen = check(OPENING)
    for needed in [("journal", "executed", None), ("journal", "executed", "undo"), ("staged", "expired", None), ("staged", "refunded", None),
                   ("staged", "cancelled", None), ("staged", "pending", None), ("blocked", "blocked", None)]:
        assert needed in seen, f"the opening no longer reaches {needed}; it reaches {sorted(seen, key=str)}"

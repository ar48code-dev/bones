"""T10: staged commits (R15, R16, R21).

A staged commit is the control for actions that have a cancel window: stage, then commit or cancel before a deadline.
The state machine lives in bones/commit.py and is pure; the engine journals the transitions. The provider port and the
clock are injected. All times are integer nanoseconds, like the engine's clock."""
import itertools

import pytest

from bones.clock import FakeClock
from bones.commit import CANCELLED, COMMITTED, EXPIRED, FAILED, PENDING, REFUNDED, StagedCommit

WINDOW_NS = 60 * 10**9


class FakeProvider:
    """In-memory provider for the unit tests (not the Simulated provider of the apps)."""

    def __init__(self, clock):
        self.clock = clock
        self.staged = {}
        self.calls = []
        self.counter = itertools.count(1)

    def stage(self, payload, idempotency_key):
        self.calls.append("stage")
        ref = f"ref-{next(self.counter)}"
        self.staged[ref] = {"status": PENDING, "amount": None}
        return ref, self.clock() + WINDOW_NS

    def commit(self, ref, amount):
        self.calls.append("commit")
        rec = self.staged.get(ref)
        if not rec or rec["status"] not in (PENDING, COMMITTED):
            return FAILED
        rec["status"], rec["amount"] = COMMITTED, rec["amount"] if rec["amount"] is not None else amount
        return COMMITTED

    def cancel(self, ref):
        self.calls.append("cancel")
        rec = self.staged.get(ref)
        if not rec or rec["status"] != PENDING:
            return FAILED
        rec["status"] = CANCELLED
        return CANCELLED

    def refund(self, ref, amount):
        self.calls.append("refund")
        rec = self.staged.get(ref)
        if not rec or rec["status"] != COMMITTED:
            return FAILED
        rec["status"] = REFUNDED
        return REFUNDED

    def status(self, ref):
        rec = self.staged.get(ref)
        return rec["status"] if rec else None


@pytest.fixture
def parts():
    clock = FakeClock(1_000)
    provider = FakeProvider(clock)
    return clock, provider, StagedCommit(provider, clock=clock)


def test_stage_returns_a_ref_and_a_deadline_one_window_ahead(parts):
    clock, provider, commit = parts
    ref, expires_at = commit.stage({"amount": 100}, "k1")
    assert expires_at == 1_000 + WINDOW_NS
    assert commit.status(ref) == PENDING


def test_commit_transitions_pending_to_committed(parts):
    _, provider, commit = parts
    ref, _ = commit.stage({"amount": 100}, "k1")
    assert commit.commit(ref, 100) == COMMITTED
    assert commit.status(ref) == COMMITTED
    assert provider.staged[ref]["amount"] == 100
    assert commit.amount(ref) == 100


def test_commit_is_idempotent_and_the_first_amount_wins(parts):
    _, provider, commit = parts
    ref, _ = commit.stage({"amount": 100}, "k1")
    assert commit.commit(ref, 60) == COMMITTED
    assert commit.commit(ref, 100) == COMMITTED
    assert commit.amount(ref) == 60
    assert provider.calls.count("commit") == 1          # the provider was asked once


def test_commit_above_the_staged_amount_is_refused_and_stays_pending(parts):
    _, provider, commit = parts
    ref, _ = commit.stage({"amount": 100}, "k1")
    assert commit.commit(ref, 101) == FAILED
    assert commit.status(ref) == PENDING
    assert "commit" not in provider.calls               # never reached the provider
    assert commit.commit(ref, 100) == COMMITTED         # the right amount still works


def test_commit_of_a_non_positive_amount_is_refused(parts):
    _, _, commit = parts
    ref, _ = commit.stage({"amount": 100}, "k1")
    assert commit.commit(ref, 0) == FAILED
    assert commit.commit(ref, -5) == FAILED
    assert commit.status(ref) == PENDING


def test_cancel_transitions_pending_to_cancelled_and_is_idempotent(parts):
    _, provider, commit = parts
    ref, _ = commit.stage({"amount": 100}, "k1")
    assert commit.cancel(ref) == CANCELLED
    assert commit.cancel(ref) == CANCELLED
    assert commit.status(ref) == CANCELLED
    assert provider.calls.count("cancel") == 1


def test_commit_after_cancel_fails(parts):
    _, _, commit = parts
    ref, _ = commit.stage({"amount": 100}, "k1")
    commit.cancel(ref)
    assert commit.commit(ref, 100) == FAILED
    assert commit.status(ref) == CANCELLED


def test_cancel_after_commit_fails(parts):
    _, _, commit = parts
    ref, _ = commit.stage({"amount": 100}, "k1")
    commit.commit(ref, 100)
    assert commit.cancel(ref) == FAILED
    assert commit.status(ref) == COMMITTED


def test_commit_at_or_after_the_deadline_is_refused_and_the_payment_expires(parts):
    clock, provider, commit = parts
    ref, expires_at = commit.stage({"amount": 100}, "k1")
    clock.set(expires_at)                                # the window is over at the deadline itself
    assert commit.commit(ref, 100) == FAILED
    assert commit.status(ref) == EXPIRED
    assert provider.status(ref) == CANCELLED


def test_expiry_cancels_the_authorization_at_the_provider(parts):
    clock, provider, commit = parts
    ref, expires_at = commit.stage({"amount": 100}, "k1")
    clock.set(expires_at - 1)
    assert commit.check_expiry(ref) is None              # still inside the window
    assert commit.status(ref) == PENDING
    clock.set(expires_at)
    assert commit.check_expiry(ref) == EXPIRED
    assert commit.status(ref) == EXPIRED
    assert provider.status(ref) == CANCELLED             # the hold is really released
    assert commit.check_expiry(ref) is None              # final: nothing more happens
    assert provider.calls.count("cancel") == 1


def test_expiry_is_a_noop_after_commit(parts):
    clock, _, commit = parts
    ref, expires_at = commit.stage({"amount": 100}, "k1")
    commit.commit(ref, 100)
    clock.set(expires_at + 1)
    assert commit.check_expiry(ref) is None
    assert commit.status(ref) == COMMITTED


def test_a_provider_error_on_commit_makes_the_state_failed():
    clock = FakeClock(0)
    provider = FakeProvider(clock)
    commit = StagedCommit(provider, clock=clock)
    ref, _ = commit.stage({"amount": 100}, "k1")
    provider.staged[ref]["status"] = CANCELLED           # provider lost track behind our back
    assert commit.commit(ref, 100) == FAILED
    assert commit.status(ref) == FAILED


def test_refund_only_after_capture_and_it_is_a_new_state_not_an_undo(parts):
    _, _, commit = parts
    ref, _ = commit.stage({"amount": 100}, "k1")
    assert commit.refund(ref, 100) == FAILED
    commit.commit(ref, 100)
    assert commit.refund(ref, 101) == FAILED             # cannot refund more than was captured
    assert commit.refund(ref, 100) == REFUNDED
    assert commit.status(ref) == REFUNDED


def test_idempotency_key_replays_the_same_ref_without_a_second_stage(parts):
    _, provider, commit = parts
    ref1, e1 = commit.stage({"amount": 100}, "k1")
    ref2, e2 = commit.stage({"amount": 100}, "k1")
    assert (ref1, e1) == (ref2, e2)
    assert provider.calls.count("stage") == 1


def test_a_different_key_gives_a_different_ref(parts):
    _, _, commit = parts
    assert commit.stage({"amount": 1}, "k1")[0] != commit.stage({"amount": 1}, "k2")[0]


def test_the_same_key_with_a_different_payload_is_refused(parts):
    _, _, commit = parts
    commit.stage({"amount": 100}, "k1")
    with pytest.raises(ValueError):
        commit.stage({"amount": 999}, "k1")


def test_stage_requires_a_positive_integer_amount(parts):
    _, _, commit = parts
    for bad in ({}, {"amount": 0}, {"amount": -1}, {"amount": 1.5}, {"amount": "10"}, {"amount": True}):
        with pytest.raises(ValueError):
            commit.stage(bad, f"k-{bad}")


def test_status_of_an_unknown_ref_is_none(parts):
    _, _, commit = parts
    assert commit.status("no-such-ref") is None


# --- views(): the read-only snapshot the timeline (T14) is built from ------------------------------------------------
def test_views_show_every_staged_commit_with_its_times_and_cannot_change_the_machine(parts):
    clock, provider, commit = parts
    ref1, exp1 = commit.stage({"amount": 100, "label": "rent"}, "k1")
    clock.advance(50)
    ref2, exp2 = commit.stage({"amount": 30}, "k2")
    commit.commit(ref2, 30)
    views = commit.views()
    assert [v.ref for v in views] == [ref1, ref2]                       # in the order they were staged
    first, second = views
    assert (first.status, first.amount, first.staged_at, first.expires_at, first.captured_at) == (PENDING, None, 1_000, exp1, None)
    assert (second.status, second.amount, second.staged_at, second.captured_at) == (COMMITTED, 30, 1_050, 1_050)
    assert first.payload == {"amount": 100, "label": "rent"}
    first.payload["amount"] = 999999                                    # a view is a copy: editing it changes nothing
    assert commit.views()[0].payload["amount"] == 100
    assert commit.commit(ref1, 100) == COMMITTED


def test_views_follow_every_state_change(parts):
    clock, provider, commit = parts
    refs = [commit.stage({"amount": 10}, f"k{i}")[0] for i in range(4)]
    commit.commit(refs[0], 10)
    commit.refund(refs[0], 10)
    commit.cancel(refs[1])
    clock.set(1_000 + WINDOW_NS)
    commit.check_expiry(refs[2])
    states = {v.ref: v.status for v in commit.views()}
    assert states == {refs[0]: REFUNDED, refs[1]: CANCELLED, refs[2]: EXPIRED, refs[3]: PENDING}


def test_views_of_nothing_is_empty(parts):
    assert parts[2].views() == ()

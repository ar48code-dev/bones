"""T10: staged commits (R15, R16). Written before the code.

A staged commit is the control for actions that have a cancel window: stage, then commit or cancel before a deadline.
The state machine lives in bones/commit.py and is pure; the engine journals the transitions. The provider port is injectable
(SimulatedProvider for the apps, PayPal for an optional real provider)."""
import itertools
import time

import pytest

from bones.commit import CANCELLED, COMMITTED, EXPIRED, FAILED, PENDING, Provider, StagedCommit


class FakeProvider(Provider):
    """A tiny in-memory provider for the unit tests: stage returns a ref, commit/cancel are idempotent, refund is separate."""
    def __init__(self):
        self.staged = {}
        self.ref_counter = itertools.count(1)

    def stage(self, payload, idempotency_key):
        ref = f"ref-{next(self.ref_counter)}"
        self.staged[ref] = {"payload": payload, "key": idempotency_key, "status": PENDING, "amount": None, "captured_at": None}
        return ref, time.time() + 60.0

    def commit(self, ref, amount):
        rec = self.staged.get(ref)
        if not rec or rec["status"] not in (PENDING, COMMITTED):
            return FAILED
        if rec["status"] == COMMITTED:
            return COMMITTED
        rec["status"] = COMMITTED
        rec["amount"] = amount
        rec["captured_at"] = time.time()
        return COMMITTED

    def cancel(self, ref):
        rec = self.staged.get(ref)
        if not rec or rec["status"] != PENDING:
            return FAILED
        rec["status"] = CANCELLED
        return CANCELLED

    def refund(self, ref, amount):
        rec = self.staged.get(ref)
        if not rec or rec["status"] != COMMITTED:
            return FAILED
        rec["status"] = "REFUNDED"
        return "REFUNDED"

    def status(self, ref):
        rec = self.staged.get(ref)
        return rec["status"] if rec else None


def test_stage_returns_a_ref_and_a_deadline():
    provider = FakeProvider()
    commit = StagedCommit(provider, clock=lambda: 0.0)
    ref, expires_at = commit.stage({"payee": "alice", "amount": 100}, idempotency_key="abc123")
    assert ref and expires_at > 0.0
    assert commit.status(ref) == PENDING


def test_commit_transitions_pending_to_committed():
    provider = FakeProvider()
    commit = StagedCommit(provider, clock=lambda: 0.0)
    ref, _ = commit.stage({"amount": 100}, "k1")
    assert commit.commit(ref, 100) == COMMITTED
    assert commit.status(ref) == COMMITTED
    assert provider.staged[ref]["amount"] == 100 and provider.staged[ref]["captured_at"] is not None


def test_commit_is_idempotent():
    provider = FakeProvider()
    commit = StagedCommit(provider, clock=lambda: 0.0)
    ref, _ = commit.stage({"amount": 100}, "k1")
    assert commit.commit(ref, 100) == COMMITTED
    assert commit.commit(ref, 100) == COMMITTED
    assert commit.commit(ref, 50) == COMMITTED   # amount cannot change after the first commit


def test_cancel_transitions_pending_to_cancelled():
    provider = FakeProvider()
    commit = StagedCommit(provider, clock=lambda: 0.0)
    ref, _ = commit.stage({"amount": 100}, "k1")
    assert commit.cancel(ref) == CANCELLED
    assert commit.status(ref) == CANCELLED


def test_cancel_is_idempotent():
    provider = FakeProvider()
    commit = StagedCommit(provider, clock=lambda: 0.0)
    ref, _ = commit.stage({"amount": 100}, "k1")
    assert commit.cancel(ref) == CANCELLED
    assert commit.cancel(ref) == CANCELLED


def test_commit_after_cancel_fails():
    provider = FakeProvider()
    commit = StagedCommit(provider, clock=lambda: 0.0)
    ref, _ = commit.stage({"amount": 100}, "k1")
    commit.cancel(ref)
    assert commit.commit(ref, 100) == FAILED
    assert commit.status(ref) == CANCELLED


def test_cancel_after_commit_fails():
    provider = FakeProvider()
    commit = StagedCommit(provider, clock=lambda: 0.0)
    ref, _ = commit.stage({"amount": 100}, "k1")
    commit.commit(ref, 100)
    assert commit.cancel(ref) == FAILED
    assert commit.status(ref) == COMMITTED


def test_expiry_cancels_at_the_deadline():
    now = [0.0]
    provider = FakeProvider()
    commit = StagedCommit(provider, clock=lambda: now[0])
    ref, expires_at = commit.stage({"amount": 100}, "k1")
    now[0] = expires_at + 1.0
    assert commit.check_expiry(ref) == EXPIRED
    assert commit.status(ref) == EXPIRED  # R15: states are PENDING -> COMMITTED | CANCELLED | EXPIRED | FAILED


def test_expiry_is_a_noop_after_commit():
    now = [0.0]
    provider = FakeProvider()
    commit = StagedCommit(provider, clock=lambda: now[0])
    ref, expires_at = commit.stage({"amount": 100}, "k1")
    commit.commit(ref, 100)
    now[0] = expires_at + 1.0
    assert commit.check_expiry(ref) is None
    assert commit.status(ref) == COMMITTED


def test_refund_only_after_capture():
    provider = FakeProvider()
    commit = StagedCommit(provider, clock=lambda: 0.0)
    ref, _ = commit.stage({"amount": 100}, "k1")
    assert commit.refund(ref, 100) == FAILED
    commit.commit(ref, 100)
    assert commit.refund(ref, 100) == "REFUNDED"


def test_idempotency_key_replays_the_same_ref():
    provider = FakeProvider()
    commit = StagedCommit(provider, clock=lambda: 0.0)
    ref1, _ = commit.stage({"amount": 100}, "k1")
    ref2, _ = commit.stage({"amount": 100}, "k1")
    assert ref1 == ref2 and commit.status(ref1) == PENDING


def test_a_different_key_gives_a_different_ref():
    provider = FakeProvider()
    commit = StagedCommit(provider, clock=lambda: 0.0)
    ref1, _ = commit.stage({"amount": 100}, "k1")
    ref2, _ = commit.stage({"amount": 100}, "k2")
    assert ref1 != ref2


def test_status_of_unknown_ref_is_none():
    provider = FakeProvider()
    commit = StagedCommit(provider, clock=lambda: 0.0)
    assert commit.status("no-such-ref") is None


# --- Property P10 and P11 will be added after the unit tests pass --------------------------------------------

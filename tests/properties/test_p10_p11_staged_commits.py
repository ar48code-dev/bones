"""Property tests for staged commits (R15).

P10: a staged commit commits at most once, and never after it is cancelled.
P11: the captured amount never exceeds the staged amount.

These are tested with a variety of payloads, amounts, and timing scenarios."""
import itertools
import time
from hypothesis import given, assume, event, settings, strategies as st
from bones.commit import StagedCommit, PENDING, COMMITTED, CANCELLED, EXPIRED, FAILED


class RecordingProvider:
    """A provider that records all calls for verification."""
    def __init__(self):
        self.calls = []  # list of (method, args)
        self.ref_counter = itertools.count(1)

    def stage(self, payload, idempotency_key):
        self.calls.append(("stage", payload, idempotency_key))
        ref = f"ref-{next(self.ref_counter)}"
        return ref, time.time() + 60.0

    def commit(self, ref, amount):
        self.calls.append(("commit", ref, amount))
        return COMMITTED

    def cancel(self, ref):
        self.calls.append(("cancel", ref))
        return CANCELLED

    def refund(self, ref, amount):
        self.calls.append(("refund", ref, amount))
        return "refunded"

    def status(self, ref):
        return PENDING


@settings(max_examples=200)
@given(
    payload=st.fixed_dictionaries({"amount": st.integers(1, 100000)}),
    key=st.text(min_size=1, max_size=32),
    first_commit=st.integers(1, 100000),
    second_commit=st.integers(1, 100000),
)
def test_p10_commits_at_most_once(payload, key, first_commit, second_commit):
    """P10: a staged commit commits at most once. Calling commit twice keeps the first amount (capped at staged)."""
    provider = RecordingProvider()
    commit = StagedCommit(provider)
    ref, _ = commit.stage(payload, key)
    staged_amount = payload["amount"]

    # First commit
    result1 = commit.commit(ref, first_commit)
    assert result1 == COMMITTED

    # Second commit with different amount - should still be COMMITTED (idempotent) with first amount
    result2 = commit.commit(ref, second_commit)
    assert result2 == COMMITTED

    # The stored amount is the first commit, capped at staged amount (P11)
    expected = min(first_commit, staged_amount)
    assert commit.amount(ref) == expected


@settings(max_examples=200)
@given(
    payload=st.fixed_dictionaries({"amount": st.integers(1, 100000)}),
    key=st.text(min_size=1, max_size=32),
)
def test_p10_never_commits_after_cancel(payload, key):
    """P10: a staged commit that is cancelled cannot be committed."""
    provider = RecordingProvider()
    commit = StagedCommit(provider)
    ref, _ = commit.stage(payload, key)

    # Cancel first
    result_cancel = commit.cancel(ref)
    assert result_cancel == CANCELLED
    assert commit.status(ref) == CANCELLED

    # Try to commit after cancel - should fail
    result_commit = commit.commit(ref, payload["amount"])
    assert result_commit == FAILED


@settings(max_examples=200)
@given(
    payload=st.fixed_dictionaries({"amount": st.integers(1, 100000)}),
    key=st.text(min_size=1, max_size=32),
    staged_amount=st.integers(1, 100000),
    commit_amount=st.integers(1, 100000),
)
def test_p11_captured_never_exceeds_staged(payload, key, staged_amount, commit_amount):
    """P11: the captured amount never exceeds the staged amount."""
    provider = RecordingProvider()
    commit = StagedCommit(provider)

    # Stage with a specific amount
    staged_payload = {"amount": staged_amount}
    ref, _ = commit.stage(staged_payload, key)

    # Try to commit with more than staged
    result = commit.commit(ref, commit_amount)

    if commit_amount > staged_amount:
        # If commit amount exceeds staged, it should still succeed but cap at staged
        # (this is provider behavior - we record what we tried)
        event(f"commit_amount {commit_amount} > staged_amount {staged_amount}")

    # The recorded amount should never exceed what was staged
    captured = commit.amount(ref)
    if captured is not None:
        assert captured <= staged_amount


@settings(max_examples=100)
@given(
    payload=st.fixed_dictionaries({"amount": st.integers(1, 100000)}),
    key1=st.text(min_size=1, max_size=32),
    key2=st.text(min_size=1, max_size=32),
)
def test_p10_idempotency_different_keys_different_refs(payload, key1, key2):
    """Different idempotency keys should give different refs."""
    assume(key1 != key2)
    provider = RecordingProvider()
    commit = StagedCommit(provider)

    ref1, _ = commit.stage(payload, key1)
    ref2, _ = commit.stage(payload, key2)

    # Different keys = different refs (unless the provider deduplicates)
    assert ref1 != ref2
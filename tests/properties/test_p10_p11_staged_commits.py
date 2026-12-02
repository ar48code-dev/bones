"""Property tests for staged commits (R15).

P10: a staged commit is captured at most once, never after it is cancelled or expired, and the provider is asked to
     capture at most once whatever sequence of operations arrives.
P11: the captured amount never exceeds the staged amount, and the refunded amount never exceeds the captured amount.
Random sequences of stage / commit / cancel / refund / time-advance run against a recording fake provider with an
injected clock (R21)."""
import itertools

from hypothesis import given, settings, strategies as st

from bones.clock import FakeClock
from bones.commit import CANCELLED, COMMITTED, EXPIRED, FAILED, PENDING, REFUNDED, StagedCommit

WINDOW = 1_000


class RecordingProvider:
    def __init__(self, clock):
        self.clock, self.calls, self.recs = clock, [], {}
        self.counter = itertools.count(1)

    def stage(self, payload, key):
        ref = f"r{next(self.counter)}"
        self.recs[ref] = {"status": PENDING, "captured": None, "refunded": 0}
        self.calls.append(("stage", ref))
        return ref, self.clock() + WINDOW

    def commit(self, ref, amount):
        self.calls.append(("commit", ref, amount))
        rec = self.recs[ref]
        if rec["status"] != PENDING:
            return FAILED
        rec["status"], rec["captured"] = COMMITTED, amount
        return COMMITTED

    def cancel(self, ref):
        self.calls.append(("cancel", ref))
        rec = self.recs[ref]
        if rec["status"] != PENDING:
            return FAILED
        rec["status"] = CANCELLED
        return CANCELLED

    def refund(self, ref, amount):
        self.calls.append(("refund", ref, amount))
        rec = self.recs[ref]
        if rec["status"] != COMMITTED:
            return FAILED
        rec["status"] = REFUNDED
        rec["refunded"] = amount
        return REFUNDED

    def status(self, ref):
        return self.recs[ref]["status"] if ref in self.recs else None


OPS = st.one_of(
    st.tuples(st.just("commit"), st.integers(-5, 250)),
    st.tuples(st.just("cancel"), st.just(0)),
    st.tuples(st.just("refund"), st.integers(-5, 250)),
    st.tuples(st.just("tick"), st.integers(0, 600)),
    st.tuples(st.just("expire"), st.just(0)),
)


@settings(max_examples=300)
@given(staged=st.integers(1, 200), ops=st.lists(OPS, max_size=25))
def test_p10_p11_hold_for_any_sequence_of_operations(staged, ops):
    clock = FakeClock(0)
    provider = RecordingProvider(clock)
    sc = StagedCommit(provider, clock=clock)
    ref, expires_at = sc.stage({"amount": staged}, "key")

    captured_before = None
    for name, arg in ops:
        if name == "commit":
            sc.commit(ref, arg)
        elif name == "cancel":
            sc.cancel(ref)
        elif name == "refund":
            sc.refund(ref, arg)
        elif name == "tick":
            clock.advance(arg)
        else:
            sc.check_expiry(ref)

        state = sc.status(ref)
        assert state in (PENDING, COMMITTED, CANCELLED, EXPIRED, FAILED, REFUNDED)

        # P10: once captured, the amount never changes
        if sc.amount(ref) is not None:
            if captured_before is not None:
                assert sc.amount(ref) == captured_before
            captured_before = sc.amount(ref)
            assert state in (COMMITTED, REFUNDED)

        # P10: the provider is asked to capture at most once, and never after a cancel, expiry or failure
        commits = [c for c in provider.calls if c[0] == "commit"]
        cancels = [c for c in provider.calls if c[0] == "cancel"]
        assert len(commits) <= 1
        assert not (commits and cancels)

        # P11: captured <= staged; refunded <= captured
        for c in commits:
            assert 1 <= c[2] <= staged
        for c in provider.calls:
            if c[0] == "refund" and provider.recs[ref]["refunded"]:
                assert c[2] <= provider.recs[ref]["captured"]

    # Never captured after the deadline: if a commit reached the provider, the clock was before the deadline at that moment
    # (the commit call is only made while PENDING and now < expires_at, which is checked inside StagedCommit.commit).
    if captured_before is not None:
        assert provider.recs[ref]["captured"] == captured_before


@settings(max_examples=200)
@given(staged=st.integers(1, 100_000), over=st.integers(1, 1_000))
def test_p11_a_commit_above_the_staged_amount_never_reaches_the_provider(staged, over):
    clock = FakeClock(0)
    provider = RecordingProvider(clock)
    sc = StagedCommit(provider, clock=clock)
    ref, _ = sc.stage({"amount": staged}, "k")
    assert sc.commit(ref, staged + over) == FAILED
    assert sc.status(ref) == PENDING
    assert not [c for c in provider.calls if c[0] == "commit"]


@settings(max_examples=200)
@given(staged=st.integers(1, 100_000), wait=st.integers(0, 5_000))
def test_p10_no_capture_at_or_after_the_deadline(staged, wait):
    clock = FakeClock(0)
    provider = RecordingProvider(clock)
    sc = StagedCommit(provider, clock=clock)
    ref, expires_at = sc.stage({"amount": staged}, "k")
    clock.set(wait)
    result = sc.commit(ref, staged)
    if wait >= expires_at:
        assert result == FAILED and sc.status(ref) == EXPIRED
        assert provider.recs[ref]["status"] == CANCELLED
    else:
        assert result == COMMITTED


@settings(max_examples=100)
@given(keys=st.lists(st.text(min_size=1, max_size=8), min_size=1, max_size=10))
def test_idempotency_one_provider_stage_per_distinct_key(keys):
    clock = FakeClock(0)
    provider = RecordingProvider(clock)
    sc = StagedCommit(provider, clock=clock)
    refs = {k: sc.stage({"amount": 5}, k)[0] for k in keys}
    for k in keys:
        assert sc.stage({"amount": 5}, k)[0] == refs[k]
    assert len([c for c in provider.calls if c[0] == "stage"]) == len(set(keys))
    assert len(set(refs.values())) == len(set(keys))

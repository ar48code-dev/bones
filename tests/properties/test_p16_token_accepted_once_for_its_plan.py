"""P16: a token is accepted only for the plan hash and state root it was issued for, once, before expiry (R27).

A random sequence of issue, check, consume, clock ticks and "restart the process" (a new Approver with the same secret that only knows
the used nonces the journal would give it) is run against the real Approver AND against a three-line reference model. At every check
the two must agree on accept or refuse, and on WHICH rule refuses. Also: no mutation of a token (any single character) is ever accepted."""
import base64
import hashlib

from hypothesis import given, settings, strategies as st

from bones.approval import DEFAULT_TTL_NS, Approver
from bones.clock import FakeClock
from bones.errors import Rejected

SECRET = b"p16-secret-0123456789"
HASHES = [f"{i:064x}" for i in range(1, 4)]
OPS = st.one_of(
    st.tuples(st.just("issue"), st.integers(0, 2)),
    st.tuples(st.just("check"), st.integers(0, 5), st.integers(0, 2)),
    st.tuples(st.just("consume"), st.integers(0, 5)),
    st.tuples(st.just("tick"), st.sampled_from([1, 10**9, 60 * 10**9, DEFAULT_TTL_NS - 1, DEFAULT_TTL_NS, DEFAULT_TTL_NS + 1])),
    st.tuples(st.just("restart")),
)


@settings(max_examples=300)
@given(ops=st.lists(OPS, max_size=40))
def test_the_real_approver_agrees_with_the_reference_model_on_every_check(ops):
    clock = FakeClock(10**18)
    real = Approver(secret=SECRET, clock=clock)
    tokens = []                                   # (token text, plan hash index, expires_ns)
    model_used = set()                            # indexes of consumed tokens

    for op in ops:
        if op[0] == "issue":
            tokens.append((real.issue(HASHES[op[1]]), op[1], clock() + DEFAULT_TTL_NS))
        elif op[0] == "tick":
            clock.advance(op[1])
        elif op[0] == "restart":
            # a new process: same secret, and the only thing it knows is the nonce hashes the journal would give it
            journaled = {hashlib.sha256(base64.urlsafe_b64decode(tokens[i][0].split(".")[0] + "==")[32:48]).hexdigest() for i in model_used}
            real = Approver(secret=SECRET, clock=clock, used=journaled)
        elif tokens:
            index = op[1] % len(tokens)
            text, issued_for, expires = tokens[index]
            if op[0] == "consume":
                try:
                    real.consume(real.check(text, HASHES[issued_for]).nonce_sha256)
                    model_used.add(index)
                except Rejected:
                    pass
                continue
            asked = op[2]
            # the reference model: the rule that must refuse, or None when it must accept (reuse before expiry before plan)
            expected = "R27.reused" if index in model_used else "R27.expired" if clock() >= expires else "R27.plan_mismatch" if asked != issued_for else None
            try:
                real.check(text, HASHES[asked])
                got = None
            except Rejected as exc:
                got = exc.rule
            assert got == expected, f"token {index} issued for plan {issued_for}, checked for plan {asked}: the model says {expected}, the approver says {got}"


@settings(max_examples=150)
@given(plan=st.integers(0, 2), position=st.integers(0, 10**6), step=st.integers(1, 60))
def test_no_single_character_change_of_any_token_is_ever_accepted(plan, position, step):
    clock = FakeClock(10**18)
    ap = Approver(secret=SECRET, clock=clock)
    token = ap.issue(HASHES[plan])
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    positions = [i for i, c in enumerate(token) if c != "."]
    i = positions[position % len(positions)]
    bad = token[:i] + alphabet[(alphabet.index(token[i]) + step) % len(alphabet)] + token[i + 1:]
    try:
        ap.check(bad, HASHES[plan])
    except Rejected as exc:
        assert exc.rule == "R27.bad_token"
        return
    raise AssertionError("an altered token was accepted")


@settings(max_examples=100)
@given(wrong=st.integers(0, 2), right=st.integers(0, 2))
def test_a_token_is_accepted_for_exactly_one_plan_hash(wrong, right):
    clock = FakeClock(10**18)
    ap = Approver(secret=SECRET, clock=clock)
    token = ap.issue(HASHES[right])
    try:
        ap.check(token, HASHES[wrong])
        accepted = True
    except Rejected as exc:
        assert exc.rule == "R27.plan_mismatch"
        accepted = False
    assert accepted == (wrong == right)

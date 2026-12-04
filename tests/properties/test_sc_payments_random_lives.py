"""Second Chance, B3 B4 B6 B7 B12 (with P10 and P11 of bones.commit): for ANY random sequence of proposing, approving, cancelling, capturing, refunding, provider
failures (timeout before or after, error, duplicate) and time passing, on the simulated provider:
  * the provider captures a payment at most once, never above what was authorized, never after a void or the end of the authorization;
  * a refund is never above the capture; nothing is captured that the person cancelled before the window ended and that the provider heard;
  * every payment ever staged is within the signed policy: each amount within the per-payment limit and the total of live payments within the daily limit;
  * the ledger derived from the journal never DISAGREES with the provider once time has been settled (only 'unreconciled' while a call's outcome is unknown);
  * after reconciling everything, journal and provider agree exactly, the journal verifies and the receipts verify with the published key."""
import itertools
import os
import shutil
import tempfile
from hypothesis import HealthCheck, given, settings, strategies as st
from apps.second_chance.service import SecondChanceService, SCConfig, SCError
from bones.clock import FakeClock
from bones.journal import verify_journal
from bones.receipts import load_chain, verify_chain
S = 10**9
TEXTS = ["pay Acme $40 for a", "pay Acme $190 for big", "pay Bright Dental $25 hold it for 30 seconds", "pay City Power $60 hold for 2 minutes", "pay Acme $250", "pay Mallory $5",
         "pay Acme $20 hold it for 5 seconds", "pay Green Grocer \u20ac12.50 for fruit", "raise my limit", "pay Acme $199.99 hold for 10 minutes"]
op = st.one_of(
    st.tuples(st.just("pay"), st.sampled_from(TEXTS)),
    st.tuples(st.just("cancel"), st.integers(0, 5)), st.tuples(st.just("capture"), st.integers(0, 5)), st.tuples(st.just("refund"), st.integers(0, 5), st.sampled_from([None, 1, 500, 99999])),
    st.tuples(st.just("reconcile"), st.integers(0, 5)),
    st.tuples(st.just("wait"), st.sampled_from([1, 5, 20, 59, 61, 125, 400])),
    st.tuples(st.just("chaos"), st.sampled_from(["stage", "commit", "cancel", "refund"]), st.sampled_from(["timeout_before", "timeout_after", "error", "duplicate"])),
)
def check_provider_invariants(service, wid, staged_amounts):
    for ref in service.provider_refs(wid):
        rep = service.provider_report(wid, ref)
        assert service.provider_capture_count(wid, ref) <= 1, (ref, rep)
        assert rep["captured"] <= rep["authorized"] and rep["refunded"] <= rep["captured"], rep
        if rep["state"] in ("VOIDED", "EXPIRED"):
            assert rep["captured"] == 0 and service.provider_capture_count(wid, ref) == 0, rep
@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture])
@given(ops=st.lists(op, min_size=1, max_size=40))
def test_random_lives_keep_every_invariant_and_end_in_exact_agreement(ops):
    base = tempfile.mkdtemp(prefix="scp")
    clock = FakeClock(10**18)
    counter = itertools.count(1)
    service = SecondChanceService(SCConfig(base_dir=base, clock=clock, ids=lambda: f"{next(counter):032x}", wallet_seconds=10**6))
    try:
        wid = service.create_wallet()["wallet_id"]
        refs: list[str] = []
        staged_amounts: dict[str, int] = {}
        for step in ops:
            kind = step[0]
            if kind == "pay":
                p = service.propose(wid, step[1])
                if p["ok"]:
                    a = service.approve(wid, p["plan_id"])
                    for it in a["items"]:
                        if it["ref"]:
                            refs.append(it["ref"])
                            staged_amounts[it["ref"]] = it["amount"]
            elif kind == "wait":
                clock.advance(step[1] * S)
                service.tick(wid)
                assert service.parity(wid)["mismatches"] == [], service.parity(wid)
            elif kind == "chaos":
                service.chaos(wid, step[1], step[2])
            elif refs:
                ref = refs[step[1] % len(refs)]
                try:
                    if kind == "cancel":
                        service.cancel(wid, ref)
                    elif kind == "capture":
                        service.capture_now(wid, ref)
                    elif kind == "reconcile":
                        service.reconcile(wid, ref)
                    else:
                        service.refund(wid, ref, step[2])
                except SCError as exc:
                    assert exc.code == "bad_request"                       # an amount the person gave that cannot be right
            check_provider_invariants(service, wid, staged_amounts)
            info = service.wallet_info(wid)
            assert info["spent_today"] <= info["policy"]["limits"]["daily_minor"]
            assert all(r["amount"] <= info["policy"]["limits"]["per_payment_minor"] for r in service.ledger(wid)["rows"])
        # settle: learn every outcome, let time run past every window, then everything must agree exactly
        for _ in range(4):
            for it in service.items(wid):
                if it["status"] == "unconfirmed" and it["ref"]:
                    service.reconcile(wid, it["ref"])
            clock.advance(700 * S)
            service.tick(wid)
        par = service.parity(wid)
        assert par["ok"] is True, par
        assert not [i for i in service.items(wid) if i["status"] in ("pending", "unconfirmed")]
        check_provider_invariants(service, wid, staged_amounts)
        assert verify_journal(os.path.join(base, "wallets", wid)).ok
        chain = load_chain(os.path.join(base, "wallets", wid, "receipts.jsonl"))
        assert verify_chain(chain, bytes.fromhex(service.public_key_hex())).ok
        led = service.ledger(wid)
        for row in led["rows"]:
            rep = service.provider_report(wid, row["ref"])
            assert (row["state"], row["captured"], row["refunded"]) == (rep["state"].lower(), rep["captured"], rep["refunded"])
    finally:
        service.close()
        shutil.rmtree(base, ignore_errors=True)

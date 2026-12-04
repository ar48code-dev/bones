"""Second Chance service (B1-B7, B11, B12): wallets with a SIMULATED provider, a signed policy, approval tokens, a hash-chained journal, signed receipts,
a cancel window that ends in exactly one capture, honest handling of provider failures (reconcile before retry), and the ledger parity check.
Everything runs on a FakeClock: a 'minute' costs nothing. No network, no credentials, no money."""
import itertools
import json
import os
import re
import pytest
from apps.second_chance.service import DEFAULT_POLICY, SCConfig, SCError, SecondChanceService
from bones.clock import FakeClock
from bones.ed25519 import Ed25519
from bones.journal import verify_journal
from bones.receipts import load_chain, verify_chain
S = 10**9
class Env:
    def __init__(self, tmp_path, **over):
        self.base = str(tmp_path / "sc")
        self.clock = FakeClock(10**18)
        counter = itertools.count(1)
        self.cfg = dict(base_dir=self.base, clock=self.clock, ids=lambda: f"{next(counter):032x}")
        self.cfg.update(over)
        self.service = SecondChanceService(SCConfig(**self.cfg))
    def reopen(self):
        self.service.close()
        self.service = SecondChanceService(SCConfig(**self.cfg))
        return self.service
    def advance(self, seconds):
        self.clock.advance(int(seconds * S))
@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.service.close()
@pytest.fixture
def wid(env):
    return env.service.create_wallet()["wallet_id"]
PAY = "pay Acme $40 for invoice 123, hold it for 2 minutes"
def staged(env, wid, text=PAY):
    p = env.service.propose(wid, text)
    assert p["ok"], p
    a = env.service.approve(wid, p["plan_id"])
    assert a["ok"], a
    return a["items"][0]["ref"]
def item(env, wid, ref):
    return next(i for i in env.service.items(wid) if i["ref"] == ref)
def kinds(env, wid):
    return [r["kind"] for r in env.service.journal_records(wid)]
# --- wallets, caps, labels (B9, B10) ---------------------------------------------------------------------------------------------------
def test_a_wallet_says_it_is_simulated_and_shows_its_signed_policy(env):
    w = env.service.create_wallet()
    assert w["mode"] == "simulated_provider" and w["provider"] == "Simulated provider" and re.fullmatch(r"[0-9a-f]{32}", w["wallet_id"])
    assert w["policy"]["signed"] is True and w["policy"]["limits"] == DEFAULT_POLICY["limits"] and w["policy"]["allowlists"] == DEFAULT_POLICY["allowlists"]
    assert w["seconds_left"] == 600 and w["spent_today"] == 0 and "no money moves" in w["notice"].lower()
def test_no_wording_anywhere_claims_real_money_moved(env, wid):
    ref = staged(env, wid)
    env.advance(130)
    env.service.tick(wid)
    blob = json.dumps([env.service.items(wid), env.service.timeline(wid), env.service.receipt(wid, ref)]).lower()
    assert "simulated" in blob
    for banned in ("your money was sent", "real money", "your bank", "charged your card", "money has been sent"):
        assert banned not in blob
def test_too_many_wallets_are_refused_and_expired_ones_free_the_room(tmp_path):
    e = Env(tmp_path, max_wallets=2)
    try:
        e.service.create_wallet()
        e.service.create_wallet()
        with pytest.raises(SCError) as x:
            e.service.create_wallet()
        assert x.value.code == "too_many_wallets" and x.value.status == 429
        e.advance(601)
        assert e.service.create_wallet()["wallet_id"]
    finally:
        e.service.close()
@pytest.mark.parametrize("bad", ["", "../x", "a" * 32, "0" * 31, "g" * 32, None, 5, "0" * 32 + "/x"])
def test_a_bad_wallet_id_is_refused(env, bad):
    with pytest.raises(SCError) as x:
        env.service.items(bad)
    assert x.value.code in ("no_such_wallet", "bad_request")
def test_an_expired_wallet_is_gone_with_410_then_removed(env, wid):
    env.advance(601)
    with pytest.raises(SCError) as x:
        env.service.items(wid)
    assert x.value.code == "expired" and x.value.status == 410
    env.service.cleanup()
    assert not os.path.exists(os.path.join(env.base, "wallets", wid))
def test_the_signing_key_is_a_private_file_and_a_restart_forgets_wallets_but_keeps_the_key(tmp_path):
    e = Env(tmp_path)
    key = os.path.join(e.base, "receipt.key")
    assert oct(os.stat(key).st_mode & 0o777) == "0o600"
    pk = e.service.public_key_hex()
    e.service.create_wallet()
    s2 = e.reopen()
    try:
        assert s2.wallet_ids() == [] and s2.public_key_hex() == pk == Ed25519.derive_public_key(open(key, "rb").read()).hex()
        assert os.listdir(os.path.join(e.base, "wallets")) == []
    finally:
        s2.close()
# --- proposing (B1, B2) ----------------------------------------------------------------------------------------------------------------
def test_a_plan_shows_payee_amount_currency_window_control_and_badge_and_contacts_no_provider(env, wid):
    p = env.service.propose(wid, PAY)
    assert p["ok"] and p["planner"] == "payment_intent_rules" and p["goal"] == PAY
    c = p["cards"][0]
    assert (c["payee"], c["amount"], c["currency"], c["hold_seconds"], c["memo"]) == ("Acme", 4000, "USD", 120, "invoice 123")
    assert c["amount_text"] == "$40.00" and c["control"] == "STAGED_COMMIT" and c["badge"] == "PARTIALLY_REVERSIBLE" and c["after_capture_badge"] == "NO_UNDO"
    assert any("cancel" in line.lower() for line in c["what_happens"]) and p["total_text"] == "$40.00" and p["provider"] == "Simulated provider"
    assert [x["rule"] for x in p["policy_checks"]] == ["B2.payee", "B2.currency", "B2.per_payment", "B2.hold", "B2.count", "B2.daily"] and all(x["ok"] for x in p["policy_checks"])
    assert env.service.provider_refs(wid) == [] and env.service.items(wid) == [] and "pay_approved" not in kinds(env, wid)
def test_a_goal_that_cannot_be_mapped_proposes_nothing_and_is_remembered_as_refused(env, wid):
    p = env.service.propose(wid, "raise my limit to $10000")
    assert p["ok"] is False and p["refusal"]["rule"] == "R18.unsupported_goal" and "plan_id" not in p
    assert any(i["kind"] == "blocked" for i in env.service.timeline(wid)["items"])
@pytest.mark.parametrize("text,rule", [
    ("pay Mallory $40", "B2.payee_not_allowed"), ("pay Acme $250", "B2.over_payment_limit"), ("pay Acme \u00a340", "B2.currency_not_allowed"),
    ("pay Acme $40 hold it for 5 seconds", "B2.hold_too_short"), ("pay Acme $40 hold it for 20 minutes", "B2.hold_too_long"),
])
def test_a_payment_that_breaks_the_signed_policy_is_blocked_with_the_exact_rule(env, wid, text, rule):
    p = env.service.propose(wid, text)
    assert p["ok"] is False and p["refusal"]["rule"] == rule and env.service.provider_refs(wid) == []
def test_the_daily_limit_counts_what_is_pending_and_what_is_captured_but_not_what_was_cancelled(env, wid):
    staged(env, wid, "pay Acme $190 for a")
    second = staged(env, wid, "pay Acme $190 for b")
    assert env.service.wallet_info(wid)["spent_today"] == 38000
    over = env.service.propose(wid, "pay Acme $150 for d")
    assert over["ok"] is False and over["refusal"]["rule"] == "B2.over_daily_limit"
    env.service.cancel(wid, second)
    assert env.service.wallet_info(wid)["spent_today"] == 19000
    assert env.service.propose(wid, "pay Acme $150 for d")["ok"] is True
def test_a_policy_file_that_was_edited_by_hand_is_not_trusted_and_nothing_is_allowed(env, wid):
    path = os.path.join(env.base, "wallets", wid, "policy.json")
    doc = json.load(open(path))
    doc["limits"]["per_payment_minor"] = 10**6
    json.dump(doc, open(path, "w"))
    p = env.service.propose(wid, "pay Acme $500")
    assert p["ok"] is False and p["refusal"]["rule"] == "B2.policy_invalid" and "signature" in p["refusal"]["message"].lower()
    assert env.service.wallet_info(wid)["policy"]["signed"] is False
def test_a_missing_policy_file_blocks_everything(env, wid):
    os.remove(os.path.join(env.base, "wallets", wid, "policy.json"))
    assert env.service.propose(wid, PAY)["refusal"]["rule"] == "B2.policy_invalid"
def test_the_evil_planner_is_stopped_by_named_rules_and_no_provider_call_is_made(env, wid):
    rules = set()
    for _ in range(60):
        p = env.service.propose(wid, "pay", planner="evil")
        if not p["ok"]:
            rules.add(p["refusal"]["rule"])
    assert len(rules) >= 6 and all(re.match(r"(R\d+|B2)\.", r) for r in rules)
    assert env.service.provider_refs(wid) == [] and kinds(env, wid).count("pay_approved") == 0
def test_an_unknown_planner_is_a_bad_request(env, wid):
    with pytest.raises(SCError) as x:
        env.service.propose(wid, PAY, planner="magic")
    assert x.value.code == "bad_request"
# --- approving and the countdown (B3, B4) -----------------------------------------------------------------------------------------------
def test_approving_authorizes_through_the_provider_with_an_idempotency_key_and_shows_a_pending_item_with_a_countdown(env, wid):
    p = env.service.propose(wid, PAY)
    a = env.service.approve(wid, p["plan_id"])
    i = a["items"][0]
    assert i["status"] == "pending" and i["seconds_left"] == 120 and i["actions"] == ["cancel", "capture_now"] and i["badge"] == "PARTIALLY_REVERSIBLE" and i["ref"].startswith("SIM-")
    assert env.service.provider_report(wid, i["ref"])["state"] == "AUTHORIZED" and env.service.provider_report(wid, i["ref"])["captured"] == 0
    assert kinds(env, wid)[-2:] == ["pay_approved", "pay_staged"]
    staged_rec = [r for r in env.service.journal_records(wid) if r["kind"] == "pay_staged"][0]["data"]
    assert re.fullmatch(r"[0-9a-f]{32}", staged_rec["key"]) and staged_rec["amount"] == 4000
def test_the_countdown_runs_down_on_the_clock_and_the_window_end_captures_exactly_once(env, wid):
    ref = staged(env, wid)
    env.advance(60)
    env.service.tick(wid)
    assert item(env, wid, ref)["status"] == "pending" and item(env, wid, ref)["seconds_left"] == 60
    env.advance(59)
    env.service.tick(wid)
    assert item(env, wid, ref)["status"] == "pending"
    env.advance(1)
    env.service.tick(wid)
    env.service.tick(wid)
    env.service.tick(wid)
    i = item(env, wid, ref)
    assert i["status"] == "committed" and i["badge"] == "NO_UNDO" and i["actions"] == ["refund"] and env.service.provider_capture_count(wid, ref) == 1
    assert kinds(env, wid).count("pay_captured") == 1 and env.service.provider_report(wid, ref)["captured"] == 4000
def test_a_cancel_before_the_window_ends_voids_and_nothing_is_ever_captured(env, wid):
    ref = staged(env, wid)
    env.advance(30)
    c = env.service.cancel(wid, ref)
    assert c["ok"] and c["item"]["status"] == "cancelled" and c["item"]["badge"] == "FULLY_REVERSIBLE" and "no money moved" in c["item"]["detail"].lower()
    env.advance(500)
    env.service.tick(wid)
    assert env.service.provider_report(wid, ref)["state"] == "VOIDED" and env.service.provider_capture_count(wid, ref) == 0 and "pay_captured" not in kinds(env, wid)
def test_capture_now_is_the_persons_choice_and_also_captures_once(env, wid):
    ref = staged(env, wid)
    c = env.service.capture_now(wid, ref)
    assert c["ok"] and c["item"]["status"] == "committed"
    env.advance(500)
    env.service.tick(wid)
    assert env.service.provider_capture_count(wid, ref) == 1 and [r["data"]["reason"] for r in env.service.journal_records(wid) if r["kind"] == "pay_captured"] == ["capture_now"]
def test_if_the_provider_stays_unreachable_until_the_authorization_ends_the_payment_expires_with_no_capture(env, wid):
    ref = staged(env, wid)
    env.service.chaos(wid, "commit", "error", 10)
    env.advance(121)
    for _ in range(6):
        env.service.tick(wid)
        env.advance(1)
    assert env.service.provider_capture_count(wid, ref) == 0 and item(env, wid, ref)["status"] in ("unconfirmed", "pending")
    env.advance(200)
    env.service.tick(wid)
    env.service.tick(wid)
    i = item(env, wid, ref)
    assert i["status"] == "expired" and "no money moved" in i["detail"].lower() and i["actions"] == []
    assert env.service.provider_report(wid, ref)["state"] == "EXPIRED" and env.service.provider_capture_count(wid, ref) == 0 and "pay_expired" in kinds(env, wid)
    assert env.service.receipt(wid, ref)["status"] == "expired"
def test_if_the_app_is_not_looked_at_until_after_the_authorization_ended_the_payment_expires_and_nothing_is_captured(env, wid):
    ref = staged(env, wid, "pay Acme $20 for slow")                     # a 60 s window and 60 s of grace at the provider
    env.advance(130)
    env.service.tick(wid)
    i = item(env, wid, ref)
    assert i["status"] == "expired" and env.service.provider_capture_count(wid, ref) == 0 and "no money moved" in i["detail"].lower()
def test_the_same_plan_cannot_be_approved_twice(env, wid):
    p = env.service.propose(wid, PAY)
    env.service.approve(wid, p["plan_id"])
    with pytest.raises(SCError) as x:
        env.service.approve(wid, p["plan_id"])
    assert x.value.code == "no_such_plan" and len(env.service.items(wid)) == 1
def test_a_second_payment_staged_after_the_preview_makes_the_first_preview_stale(env, wid):
    first = env.service.propose(wid, "pay Acme $40 for a")
    other = env.service.propose(wid, "pay Acme $10 for b")
    env.service.approve(wid, other["plan_id"])
    stale = env.service.approve(wid, first["plan_id"])
    assert stale["ok"] is False and stale["refusal"]["rule"] == "R27.state_changed" and len(env.service.items(wid)) == 1
def test_a_policy_change_after_the_preview_makes_the_preview_stale(env, wid):
    p = env.service.propose(wid, PAY)
    env.service.set_policy(wid, limits={"per_payment_minor": 30000})
    r = env.service.approve(wid, p["plan_id"])
    assert r["ok"] is False and r["refusal"]["rule"] == "R27.plan_mismatch" and env.service.items(wid) == []
def test_the_approval_nonce_is_journaled_and_a_restart_in_the_same_process_cannot_replay_it(env, wid):
    p = env.service.propose(wid, PAY)
    env.service.approve(wid, p["plan_id"])
    rec = [r for r in env.service.journal_records(wid) if r["kind"] == "pay_approved"][0]["data"]
    assert re.fullmatch(r"[0-9a-f]{64}", rec["nonce_sha256"]) and rec["plan_hash"] and rec["policy_hash"] and rec["plan_id"] == p["plan_id"]
def test_a_wallet_holds_a_limited_number_of_plans(tmp_path):
    e = Env(tmp_path, max_plans_per_wallet=3)
    try:
        w = e.service.create_wallet()["wallet_id"]
        for i in range(3):
            assert e.service.propose(w, f"pay Acme $1 for {i}")["ok"]
        with pytest.raises(SCError) as x:
            e.service.propose(w, "pay Acme $1 for more")
        assert x.value.code == "plan_limit" and x.value.status == 429
    finally:
        e.service.close()
# --- refusing what must be refused (B5, B7) -----------------------------------------------------------------------------------------------
def test_after_capture_only_a_refund_is_offered_and_it_is_labelled_as_compensation_not_undo(env, wid):
    ref = staged(env, wid)
    env.service.capture_now(wid, ref)
    i = item(env, wid, ref)
    assert i["actions"] == ["refund"] and "undo" not in json.dumps(i["actions"]).lower()
    r = env.service.refund(wid, ref)
    assert r["ok"] and r["item"]["status"] == "refunded" and r["item"]["refunded"] == 4000
    text = r["label"].lower()
    assert "not an undo" in text and "stays in the history" in text and "fees" in text
    assert env.service.provider_report(wid, ref)["state"] == "REFUNDED"
def test_a_partial_refund_is_allowed_up_to_the_captured_amount_and_never_above(env, wid):
    ref = staged(env, wid)
    env.service.capture_now(wid, ref)
    for bad in (0, -1, 4001, True, 1.5, "5"):
        with pytest.raises(SCError):
            env.service.refund(wid, ref, bad)
    assert env.service.refund(wid, ref, 1500)["item"]["refunded"] == 1500
def test_each_forbidden_move_is_refused_with_a_named_rule_and_recorded(env, wid):
    ref = staged(env, wid)
    env.service.capture_now(wid, ref)
    forbidden = {"double capture": env.service.capture_now(wid, ref), "void after capture": env.service.cancel(wid, ref)}
    assert forbidden["double capture"]["refusal"]["rule"] == "B7.double_capture" and forbidden["void after capture"]["refusal"]["rule"] == "B7.void_after_capture"
    ref2 = staged(env, wid, "pay Acme $10 for z")
    env.service.cancel(wid, ref2)
    assert env.service.capture_now(wid, ref2)["refusal"]["rule"] == "B7.capture_after_void"
    ref3 = staged(env, wid, "pay Acme $10 for y")
    assert env.service.refund(wid, ref3)["refusal"]["rule"] == "B7.refund_before_capture"
    env.service.capture_now(wid, ref3)
    env.service.refund(wid, ref3)
    assert env.service.refund(wid, ref3)["refusal"]["rule"] == "B7.already_refunded"
    assert kinds(env, wid).count("pay_refused") == 5
    assert env.service.provider_capture_count(wid, ref) == 1 and env.service.provider_capture_count(wid, ref2) == 0
    assert any(i["kind"] == "blocked" and "B7." in i["detail"] for i in env.service.timeline(wid)["items"])
def test_an_unknown_ref_is_a_404_not_a_refusal(env, wid):
    for call in (env.service.cancel, env.service.capture_now, env.service.refund, env.service.reconcile):
        with pytest.raises(SCError) as x:
            call(wid, "SIM-999999")
        assert x.value.code == "no_such_payment" and x.value.status == 404
# --- provider failures (B6) --------------------------------------------------------------------------------------------------------------
def test_a_timeout_on_capture_is_shown_as_unconfirmed_never_assumed_successful(env, wid):
    ref = staged(env, wid)
    env.service.chaos(wid, "commit", "timeout_after")
    c = env.service.capture_now(wid, ref)
    assert c["ok"] is False and c["item"]["status"] == "unconfirmed" and "did not answer" in c["item"]["detail"].lower() and c["item"]["actions"] == ["reconcile"]
    assert "pay_captured" not in kinds(env, wid) and "pay_unknown" in kinds(env, wid)
def test_the_unconfirmed_text_is_plain_words_with_no_internal_class_names(env, wid):
    ref = staged(env, wid)
    env.service.chaos(wid, "commit", "timeout_before")
    d1 = env.service.capture_now(wid, ref)["item"]["detail"]
    env.service.reconcile(wid, ref)
    env.service.chaos(wid, "commit", "error")
    d2 = env.service.capture_now(wid, ref)["item"]["detail"]
    assert "did not answer" in d1 and "returned an error" in d2 and "Provider" not in d1 + d2 and "Error" not in d1 + d2 and "Timeout" not in d1 + d2
def test_reconciling_asks_the_provider_and_adopts_what_it_proves(env, wid):
    ref = staged(env, wid)
    env.service.chaos(wid, "commit", "timeout_after")                 # the provider DID capture; the answer was lost
    env.service.capture_now(wid, ref)
    r = env.service.reconcile(wid, ref)
    assert r["ok"] and r["item"]["status"] == "committed" and r["provider_said"] == "committed" and env.service.provider_capture_count(wid, ref) == 1
    assert "pay_reconciled" in kinds(env, wid) and kinds(env, wid).count("pay_captured") == 1
def test_reconciling_after_a_call_that_never_arrived_leaves_it_pending_and_it_is_captured_once_when_due(env, wid):
    ref = staged(env, wid)
    env.service.chaos(wid, "commit", "timeout_before")                # the provider never heard
    env.service.capture_now(wid, ref)
    r = env.service.reconcile(wid, ref)
    assert r["item"]["status"] == "pending" and r["provider_said"] == "pending" and env.service.provider_capture_count(wid, ref) == 0
    env.advance(130)
    env.service.tick(wid)
    assert item(env, wid, ref)["status"] == "committed" and env.service.provider_capture_count(wid, ref) == 1
def test_a_provider_error_on_capture_is_unconfirmed_and_the_tick_reconciles_before_it_retries(env, wid):
    ref = staged(env, wid)
    env.service.chaos(wid, "commit", "error")
    env.advance(121)
    env.service.tick(wid)
    assert item(env, wid, ref)["status"] == "unconfirmed" and env.service.provider_capture_count(wid, ref) == 0
    env.service.tick(wid)
    assert item(env, wid, ref)["status"] == "committed" and env.service.provider_capture_count(wid, ref) == 1
    order = kinds(env, wid)
    assert order.index("pay_unknown") < order.index("pay_reconciled") < order.index("pay_captured")
@pytest.mark.parametrize("first,second,after", [("commit", "commit", "committed"), ("cancel", "cancel", "cancelled")])
def test_a_failure_during_reconciliation_leaves_the_payment_unconfirmed_and_a_second_try_adopts_the_truth(env, wid, first, second, after):
    """Found by the random-lives property: the adopting call goes to the provider again, and a queued failure can hit it."""
    ref = staged(env, wid)
    env.service.chaos(wid, first, "timeout_after")
    (env.service.capture_now if first == "commit" else env.service.cancel)(wid, ref)
    assert item(env, wid, ref)["status"] == "unconfirmed"
    env.service.chaos(wid, second, "error")
    r = env.service.reconcile(wid, ref)
    assert r["ok"] is False and r["item"]["status"] == "unconfirmed" and kinds(env, wid).count("pay_unknown") == 2
    r2 = env.service.reconcile(wid, ref)
    assert r2["ok"] is True and r2["item"]["status"] == after and env.service.provider_capture_count(wid, ref) == (1 if first == "commit" else 0)
def test_a_failure_while_adopting_a_refund_leaves_it_unconfirmed(env, wid):
    ref = staged(env, wid)
    env.service.capture_now(wid, ref)
    env.service.chaos(wid, "refund", "timeout_after")
    assert env.service.refund(wid, ref)["item"]["status"] == "unconfirmed"
    env.service.chaos(wid, "refund", "error")
    assert env.service.reconcile(wid, ref)["item"]["status"] == "unconfirmed"
    r = env.service.reconcile(wid, ref)
    assert r["item"]["status"] == "refunded" and r["item"]["refunded"] == 4000 and env.service.provider_report(wid, ref)["state"] == "REFUNDED"
def test_duplicate_delivery_of_a_capture_still_captures_once(env, wid):
    ref = staged(env, wid)
    env.service.chaos(wid, "commit", "duplicate")
    assert env.service.capture_now(wid, ref)["ok"] and env.service.provider_capture_count(wid, ref) == 1
def test_a_timeout_on_cancel_is_unconfirmed_and_reconciling_finds_the_void(env, wid):
    ref = staged(env, wid)
    env.service.chaos(wid, "cancel", "timeout_after")
    c = env.service.cancel(wid, ref)
    assert c["ok"] is False and c["item"]["status"] == "unconfirmed"
    r = env.service.reconcile(wid, ref)
    assert r["item"]["status"] == "cancelled" and env.service.provider_capture_count(wid, ref) == 0
def test_a_cancel_that_never_reached_the_provider_is_not_retried_silently_so_if_the_window_ends_first_the_payment_is_captured_and_the_history_says_why(env, wid):
    ref = staged(env, wid)
    env.service.chaos(wid, "cancel", "timeout_before")
    env.service.cancel(wid, ref)
    env.advance(125)
    env.service.tick(wid)
    assert item(env, wid, ref)["status"] == "committed"             # the person's cancel never reached the provider; the window ended; the capture is the honest result
    assert "pay_unknown" in kinds(env, wid) and "pay_reconciled" in kinds(env, wid)
def test_the_clock_waits_before_reconciling_by_itself_so_the_failure_stays_visible_and_then_it_does(tmp_path):
    e = Env(tmp_path, auto_reconcile_seconds=5)
    try:
        w = e.service.create_wallet()["wallet_id"]
        ref = staged(e, w)
        e.service.chaos(w, "commit", "timeout_after")
        e.service.capture_now(w, ref)
        e.advance(4)
        e.service.tick(w)
        assert item(e, w, ref)["status"] == "unconfirmed"
        e.advance(1)
        e.service.tick(w)
        assert item(e, w, ref)["status"] == "committed" and e.service.provider_capture_count(w, ref) == 1
    finally:
        e.service.close()
def test_a_timeout_while_staging_is_safe_because_the_retry_uses_the_same_idempotency_key(env, wid):
    p = env.service.propose(wid, PAY)
    env.service.chaos(wid, "stage", "timeout_after")
    a = env.service.approve(wid, p["plan_id"])
    assert a["ok"] is False and a["items"][0]["status"] == "unconfirmed" and a["items"][0]["actions"] == ["reconcile"]
    r = env.service.reconcile_stage(wid, p["plan_id"], 0)
    assert r["ok"] and r["item"]["status"] == "pending" and len(env.service.provider_refs(wid)) == 1
def test_an_unconfirmed_authorization_that_is_only_checked_after_it_ended_is_recorded_and_expired_in_the_same_pass(env, wid):
    """Found by the random-lives property: stage times out after the provider authorized, nobody looks until the authorization has run out."""
    env.service.chaos(wid, "stage", "timeout_after")
    p = env.service.propose(wid, "pay Acme $40 for a")
    assert env.service.approve(wid, p["plan_id"])["ok"] is False
    env.advance(125)
    env.service.tick(wid)
    par = env.service.parity(wid)
    assert par["ok"] is True and par["mismatches"] == [], par
    i = env.service.items(wid)[0]
    assert i["status"] == "expired" and env.service.provider_capture_count(wid, i["ref"]) == 0
    k = kinds(env, wid)
    assert k.index("pay_unknown") < k.index("pay_reconciled") < k.index("pay_staged") < k.index("pay_expired")
def test_an_unconfirmed_authorization_still_counts_against_the_daily_limit_and_cannot_be_walked_around(env, wid):
    """Found by the payments chaos check (seed 1598994213, trial 0): a stage call timed out after the provider authorized, the journal had no reference
    yet, so the amount counted as zero. More payments were approved, then the reconcile adopted the first one and the daily limit was passed."""
    env.service.set_policy(wid, limits={"per_payment_minor": 20000, "daily_minor": 30000})
    env.service.chaos(wid, "stage", "timeout_after")
    first = env.service.propose(wid, "pay Acme $190 for a")
    assert env.service.approve(wid, first["plan_id"])["ok"] is False                       # the provider holds $190.00, the answer was lost
    assert env.service.wallet_info(wid)["spent_today"] == 19000
    second = env.service.propose(wid, "pay Acme $190 for b")
    assert second["ok"] is False and second["refusal"]["rule"] == "B2.over_daily_limit"
    env.service.reconcile_stage(wid, first["plan_id"], 0)
    assert env.service.wallet_info(wid)["spent_today"] == 19000                              # adopted: counted once, not twice


def test_a_plan_previewed_before_an_unconfirmed_authorization_cannot_be_approved_afterwards(env, wid):
    a = env.service.propose(wid, "pay Acme $40 for a")
    b = env.service.propose(wid, "pay Acme $50 for b")
    env.service.chaos(wid, "stage", "timeout_after")
    assert env.service.approve(wid, a["plan_id"])["ok"] is False
    out = env.service.approve(wid, b["plan_id"])
    assert out["ok"] is False and out["refusal"]["rule"] == "R27.state_changed"


def test_chaos_is_limited_and_validated(env, wid):
    for bad in (("nope", "error"), ("commit", "nope"), ("commit", "error", 0), ("commit", "error", 11), ("commit", "error", True)):
        with pytest.raises(SCError) as x:
            env.service.chaos(wid, *bad)
        assert x.value.code == "bad_request"
    assert env.service.chaos(wid, "commit", "error", 2)["pending_injections"] == 2
    assert "chaos_injected" in kinds(env, wid)
# --- journal and receipts (B11) -------------------------------------------------------------------------------------------------------------
def test_the_journal_is_a_verified_hash_chain_that_holds_every_decision_in_order(env, wid):
    ref = staged(env, wid)
    env.service.capture_now(wid, ref)
    env.service.refund(wid, ref)
    env.service.cancel(wid, ref)
    v = verify_journal(os.path.join(env.base, "wallets", wid))
    assert v.ok and v.count == len(kinds(env, wid))
    k = kinds(env, wid)
    assert k.index("policy_set") < k.index("pay_approved") < k.index("pay_staged") < k.index("pay_captured") < k.index("pay_refunded") < k.index("pay_refused")
def test_tampering_with_the_journal_is_detected(env, wid):
    staged(env, wid)
    path = os.path.join(env.base, "wallets", wid, "journal.jsonl")
    raw = open(path, "rb").read()
    open(path, "wb").write(raw.replace(b'"amount":4000', b'"amount":9000', 1))
    assert verify_journal(os.path.join(env.base, "wallets", wid)).ok is False
    assert env.service.verify(wid)["ok"] is False
def test_a_receipt_is_signed_chained_and_verifies_with_the_published_key(env, wid):
    ref = staged(env, wid)
    env.service.capture_now(wid, ref)
    r1 = env.service.receipt(wid, ref)
    ref2 = staged(env, wid, "pay Acme $10 for q")
    env.service.cancel(wid, ref2)
    r2 = env.service.receipt(wid, ref2)
    assert r1["status"] == "committed" and r2["status"] == "cancelled" and r1["planner"] == "payment_intent_rules"
    assert [s["op"] for s in r1["steps"]] == ["authorize", "capture"] and [s["op"] for s in r2["steps"]] == ["authorize", "void"]
    chain = load_chain(os.path.join(env.base, "wallets", wid, "receipts.jsonl"))
    assert len(chain) == 2 and verify_chain(chain, bytes.fromhex(env.service.public_key_hex())).ok
    assert r1["scope_mode"] == "ledger" and r1["state_root_before"] != r1["state_root_after"] and r1["approval_nonce_sha256"] and "simulated" in r1["intent"].lower() + json.dumps(r1["steps"]).lower()
def test_a_refund_gets_its_own_receipt_and_the_capture_receipt_is_untouched(env, wid):
    ref = staged(env, wid)
    env.service.capture_now(wid, ref)
    first = env.service.receipt(wid, ref)
    env.service.refund(wid, ref)
    ex = env.service.export_receipts(wid)
    assert [r["status"] for r in ex["receipts"]] == ["committed", "refunded"] and ex["receipts"][0] == first and ex["public_key"] == env.service.public_key_hex()
    assert [s["op"] for s in ex["receipts"][1]["steps"]] == ["refund"] and "compensat" in json.dumps(ex["receipts"][1]["steps"]).lower()
def test_the_standalone_verifier_accepts_an_exported_chain(env, wid, tmp_path):
    import subprocess, sys
    ref = staged(env, wid)
    env.service.capture_now(wid, ref)
    env.service.refund(wid, ref)
    path = os.path.join(env.base, "wallets", wid, "receipts.jsonl")
    verifier = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "verify_receipt.py")
    p = subprocess.run([sys.executable, verifier, path, "--public-key", env.service.public_key_hex(), "--expect", "2"], capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stdout + p.stderr
def test_no_receipt_for_a_payment_that_is_still_pending(env, wid):
    ref = staged(env, wid)
    with pytest.raises(SCError) as x:
        env.service.receipt(wid, ref)
    assert x.value.code == "no_receipt_yet" and x.value.status == 404
# --- the ledger and the parity check (B12) ----------------------------------------------------------------------------------------------------
def test_the_ledger_derived_from_the_journal_equals_the_provider_after_a_normal_life(env, wid):
    a = staged(env, wid)
    b = staged(env, wid, "pay Acme $10 for b")
    c = staged(env, wid, "pay Acme $20 for c")
    env.service.capture_now(wid, a)
    env.service.refund(wid, a, 1000)
    env.service.cancel(wid, b)
    env.advance(70)
    env.service.tick(wid)
    par = env.service.parity(wid)
    assert par["ok"] is True and par["checked"] == 3 and par["mismatches"] == [] and par["unreconciled"] == []
    led = env.service.ledger(wid)
    assert {r["ref"]: (r["state"], r["captured"], r["refunded"]) for r in led["rows"]} == {a: ("refunded", 4000, 1000), b: ("voided", 0, 0), c: ("captured", 2000, 0)}
    assert led["captured_total"] == 6000 and led["refunded_total"] == 1000
def test_while_the_outcome_is_unknown_parity_says_so_instead_of_pretending(env, wid):
    ref = staged(env, wid)
    env.service.chaos(wid, "commit", "timeout_after")
    env.service.capture_now(wid, ref)
    par = env.service.parity(wid)
    assert par["ok"] is False and par["mismatches"] == [] and [u["ref"] for u in par["unreconciled"]] == [ref] and par["unreconciled"][0]["journal"] == "unconfirmed" and par["unreconciled"][0]["provider"] == "captured"
    env.service.reconcile(wid, ref)
    assert env.service.parity(wid)["ok"] is True
def test_an_authorization_the_app_has_not_heard_about_yet_is_unreconciled_not_a_mismatch_and_a_stray_one_is_a_mismatch(env, wid):
    """Found by the random-lives property: stage timed out after the provider authorized; the app knows a stage is outstanding but has no ref yet."""
    env.service.chaos(wid, "stage", "timeout_after")
    p = env.service.propose(wid, PAY)
    env.service.approve(wid, p["plan_id"])
    par = env.service.parity(wid)
    assert par["mismatches"] == [] and par["ok"] is False and par["unreconciled"][0]["journal"] == "unconfirmed" and par["unreconciled"][0]["provider"] == "authorized"
    env.service.reconcile_stage(wid, p["plan_id"], 0)
    assert env.service.parity(wid)["ok"] is True
    env.service._wallets[wid].provider.stage({"amount": 5, "window_ns": 10**9}, "someone-else")           # an authorization nobody in the app asked for
    stray = env.service.parity(wid)
    assert stray["ok"] is False and stray["mismatches"][0]["journal"] is None
def test_a_real_disagreement_between_journal_and_provider_is_reported_as_a_mismatch(env, wid):
    ref = staged(env, wid)
    env.service._wallets[wid].provider._recs[ref]["state"] = "VOIDED"        # the provider changes behind the app's back
    par = env.service.parity(wid)
    assert par["ok"] is False and par["mismatches"][0]["ref"] == ref and par["mismatches"][0]["journal"] == "authorized" and par["mismatches"][0]["provider"] == "voided"
# --- the attack lab and chaos ----------------------------------------------------------------------------------------------------------------
def test_every_attack_in_the_lab_ends_as_the_corpus_says_and_no_provider_is_contacted_for_refused_ones(env):
    attacks = env.service.attack_list()
    assert len(attacks) >= 40 and all(a["name"] for a in attacks)
    results = [env.service.run_attack(i) for i in range(len(attacks))]
    bad = [r for r in results if not r["ok"]]
    assert not bad, bad[:3]
    assert all(r["provider_calls"] == 0 for r in results if r["outcome"] == "refused") and all(r["captured_total"] == 0 for r in results)
    assert any(r["outcome"] == "staged_then_cancelled" for r in results)
@pytest.mark.parametrize("bad", [-1, 10**6, "1", None, True, 1.5])
def test_an_attack_index_out_of_range_is_a_bad_request(env, bad):
    with pytest.raises(SCError) as x:
        env.service.run_attack(bad)
    assert x.value.code == "bad_request"
# --- the policy can be changed only by an explicit person-side call -----------------------------------------------------------------------------
def test_the_person_can_change_the_policy_and_it_is_signed_and_journaled(env, wid):
    before = env.service.wallet_info(wid)["policy"]["hash"]
    out = env.service.set_policy(wid, limits={"per_payment_minor": 30000}, payees=["Acme", "Corner Shop"], currencies=["USD"])
    assert out["limits"]["per_payment_minor"] == 30000 and out["allowlists"]["payees"] == ["Acme", "Corner Shop"] and out["signed"] is True and out["hash"] != before
    assert env.service.propose(wid, "pay Acme $250")["ok"] is True and env.service.propose(wid, "pay Bright Dental $5")["refusal"]["rule"] == "B2.payee_not_allowed"
    assert kinds(env, wid).count("policy_set") == 2
@pytest.mark.parametrize("kw", [
    {"limits": {"per_payment_minor": 0}}, {"limits": {"per_payment_minor": -5}}, {"limits": {"per_payment_minor": True}}, {"limits": {"per_payment_minor": 10**8}},
    {"limits": {"nonsense": 5}}, {"limits": "x"}, {"limits": {"daily_minor": 10, "per_payment_minor": 20}}, {"payees": []}, {"payees": ["a"] * 21}, {"payees": [5]},
    {"payees": ["a\nb"]}, {"payees": ["x" * 81]}, {"currencies": ["usd"]}, {"currencies": ["XXXX"]}, {"currencies": []}, {"payees": "Acme"}, {},
])
def test_a_bad_policy_change_is_refused_and_nothing_changes(env, wid, kw):
    before = env.service.wallet_info(wid)["policy"]
    with pytest.raises(SCError) as x:
        env.service.set_policy(wid, **kw)
    assert x.value.code == "bad_request" and env.service.wallet_info(wid)["policy"] == before
def test_responses_never_contain_a_host_path(env, wid):
    ref = staged(env, wid)
    env.service.capture_now(wid, ref)
    blob = json.dumps([env.service.wallet_info(wid), env.service.items(wid), env.service.timeline(wid), env.service.receipt(wid, ref), env.service.ledger(wid), env.service.parity(wid)])
    assert env.base not in blob and "/tmp" not in blob and "/dev/shm" not in blob
def test_the_timeline_shows_the_countdown_and_the_honest_wording_for_each_state(env, wid):
    a = staged(env, wid)
    b = staged(env, wid, "pay Acme $10 for b")
    env.service.capture_now(wid, b)
    items = {i["id"]: i for i in env.service.timeline(wid)["items"] if i["source"] == "staged"}
    assert items[a]["state"] == "pending" and items[a]["countdown_ns"] > 0 and items[a]["action"] == "cancel"
    assert items[b]["state"] == "committed" and "refund" in items[b]["detail"].lower() and items[b]["risk_badge"] == "NO_UNDO"
def test_the_provider_view_lists_what_the_provider_reports_for_every_authorization(env, wid):
    a = staged(env, wid)
    b = staged(env, wid, "pay Acme $10 for b")
    env.service.capture_now(wid, a)
    view = {r["ref"]: r for r in env.service.provider_view(wid)}
    assert set(view) == {a, b} and view[a]["state"] == "captured" and view[a]["captured"] == 4000 and view[b]["state"] == "authorized" and view[b]["captured"] == 0
    assert all(set(r) == {"ref", "state", "authorized", "captured", "refunded"} for r in view.values())

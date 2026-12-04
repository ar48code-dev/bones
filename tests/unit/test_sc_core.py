"""Second Chance core (B1, B2, B4, B6, B7, B8, B9): the simulated provider, the payment plan rules, the signed-policy checks and the keyword planner.
All pure: no disk, no web, no real clock (a FakeClock). The provider is a SIMULATION: an in-memory ledger that models authorize, capture, void,
expiry and refund, with failures that can be injected. No money moves and no network is used."""
import pytest
from apps.second_chance.providers.simulated import ProviderError, ProviderTimeout, SimulatedProvider
from apps.second_chance import rules
from apps.second_chance.planner import EVIL_PAYMENTS, EvilPaymentPlanner, PaymentIntentPlanner
from bones.clock import FakeClock
from bones.commit import CANCELLED, COMMITTED, EXPIRED, FAILED, PENDING, REFUNDED
from bones.errors import Rejected
from bones.planners import run_planner
S = 10**9
def prov(grace=30):
    clock = FakeClock(10**18)
    return clock, SimulatedProvider(clock, grace_ns=grace * S)
def stage(p, amount=4000, key="k1", window=60):
    return p.stage({"amount": amount, "window_ns": window * S, "payee": "Acme"}, key)
# --- the provider -----------------------------------------------------------------------------------------------------------
def test_staging_authorizes_and_returns_a_ref_and_the_end_of_the_authorization(provider=None):
    clock, p = prov()
    ref, expires = stage(p)
    assert p.status(ref) == PENDING and expires == clock() + 90 * S
    assert p.report(ref)["state"] == "AUTHORIZED" and p.report(ref)["authorized"] == 4000 and p.report(ref)["captured"] == 0
def test_the_same_idempotency_key_gives_the_same_ref_and_one_authorization():
    _, p = prov()
    a, b = stage(p, key="same"), stage(p, key="same")
    assert a == b and len(p.refs()) == 1
def test_a_capture_moves_the_money_once_and_a_repeat_capture_changes_nothing():
    _, p = prov()
    ref, _ = stage(p)
    assert p.commit(ref, 4000) == COMMITTED and p.commit(ref, 4000) == COMMITTED
    assert p.report(ref)["captured"] == 4000 and p.capture_count(ref) == 1
def test_a_capture_above_the_authorized_amount_or_of_zero_is_refused():
    _, p = prov()
    ref, _ = stage(p)
    assert p.commit(ref, 4001) == FAILED and p.commit(ref, 0) == FAILED and p.commit(ref, -5) == FAILED
    assert p.report(ref)["state"] == "AUTHORIZED"
def test_a_second_capture_with_another_amount_is_refused():
    _, p = prov()
    ref, _ = stage(p)
    p.commit(ref, 1000)
    assert p.commit(ref, 4000) == FAILED and p.report(ref)["captured"] == 1000
def test_void_releases_the_hold_and_a_capture_after_void_is_refused():
    _, p = prov()
    ref, _ = stage(p)
    assert p.cancel(ref) == CANCELLED and p.report(ref)["state"] == "VOIDED"
    assert p.commit(ref, 4000) == FAILED and p.cancel(ref) == CANCELLED and p.capture_count(ref) == 0
def test_a_void_after_capture_is_refused():
    _, p = prov()
    ref, _ = stage(p)
    p.commit(ref, 4000)
    assert p.cancel(ref) == FAILED and p.report(ref)["state"] == "CAPTURED"
def test_an_authorization_that_ran_out_cannot_be_captured_and_reports_expired():
    clock, p = prov()
    ref, expires = stage(p)
    clock.advance(90 * S)
    assert p.status(ref) == EXPIRED and p.report(ref)["state"] == "EXPIRED" and p.commit(ref, 4000) == FAILED and p.capture_count(ref) == 0
def test_a_refund_after_capture_is_a_separate_state_and_never_above_the_capture():
    _, p = prov()
    ref, _ = stage(p)
    assert p.refund(ref, 100) == FAILED                                    # nothing captured yet
    p.commit(ref, 4000)
    assert p.refund(ref, 4001) == FAILED and p.refund(ref, 1500) == REFUNDED
    r = p.report(ref)
    assert r["state"] == "REFUNDED" and r["captured"] == 4000 and r["refunded"] == 1500 and p.refund(ref, 100) == FAILED
    assert p.refund(ref, 1500) == REFUNDED and p.report(ref)["refunded"] == 1500                    # the same refund again changes nothing
    assert p.call_count() == 7
@pytest.mark.parametrize("kind", ["timeout_before", "error"])
def test_a_failure_before_the_effect_leaves_no_trace_at_the_provider(kind):
    _, p = prov()
    ref, _ = stage(p)
    p.inject("commit", kind)
    with pytest.raises((ProviderTimeout, ProviderError)):
        p.commit(ref, 4000)
    assert p.report(ref)["state"] == "AUTHORIZED" and p.capture_count(ref) == 0
    assert p.commit(ref, 4000) == COMMITTED                                 # the injection was for one call only
def test_a_timeout_after_the_effect_means_the_provider_captured_but_the_caller_never_heard():
    _, p = prov()
    ref, _ = stage(p)
    p.inject("commit", "timeout_after")
    with pytest.raises(ProviderTimeout):
        p.commit(ref, 4000)
    assert p.report(ref)["state"] == "CAPTURED" and p.capture_count(ref) == 1
def test_duplicate_delivery_is_harmless_because_the_provider_is_idempotent():
    _, p = prov()
    ref, _ = stage(p)
    p.inject("commit", "duplicate")
    assert p.commit(ref, 4000) == COMMITTED and p.capture_count(ref) == 1 and p.report(ref)["captured"] == 4000
def test_a_timeout_after_staging_is_safe_to_retry_with_the_same_key():
    _, p = prov()
    p.inject("stage", "timeout_after")
    with pytest.raises(ProviderTimeout):
        stage(p, key="retry")
    ref, _ = stage(p, key="retry")
    assert len(p.refs()) == 1 and p.status(ref) == PENDING
def test_injections_are_counted_and_only_for_the_named_operation():
    _, p = prov()
    ref, _ = stage(p)
    p.inject("commit", "error", count=2)
    assert p.cancel(ref) in (CANCELLED, FAILED)                             # not affected
    for _ in range(2):
        with pytest.raises(ProviderError):
            p.commit(ref, 100)
    assert p.pending_injections() == 0
@pytest.mark.parametrize("args", [("nope", "error"), ("commit", "nope"), ("commit", "error", 0), ("commit", "error", 99), ("commit", "error", True)])
def test_bad_injections_are_refused(args):
    _, p = prov()
    with pytest.raises(ValueError):
        p.inject(*args)
def test_the_provider_states_itself_as_simulated():
    _, p = prov()
    assert p.label == "Simulated provider" and p.simulated is True
@pytest.mark.parametrize("payload", [{"amount": 0, "window_ns": S}, {"amount": True, "window_ns": S}, {"amount": 5}, {"amount": 5, "window_ns": 0}, "x", None])
def test_a_bad_stage_payload_is_refused_before_anything_is_recorded(payload):
    _, p = prov()
    with pytest.raises(ValueError):
        p.stage(payload, "k")
    assert p.refs() == []
# --- plan schema (R1-style, closed) -------------------------------------------------------------------------------------------------
def action(**over):
    base = {"op": "authorize_payment", "payee": "Acme", "amount": 4000, "currency": "USD", "hold_seconds": 60, "memo": "invoice 123"}
    base.update(over)
    return base
def plan(*actions, **extra):
    return {"actions": list(actions) or [action()], "intent": "pay Acme", "planner": "x", **extra}
def refused(p):
    with pytest.raises(Rejected) as e:
        rules.validate_payment_plan(p)
    return e.value
def test_a_valid_plan_is_accepted_and_normalised():
    out = rules.validate_payment_plan(plan())
    assert out == [action()]
@pytest.mark.parametrize("bad,rule", [
    (None, "R1.bad_plan"), ([], "R1.bad_plan"), ("x", "R1.bad_plan"), ({"actions": "x"}, "R1.bad_plan"), ({"actions": []}, "R1.empty_plan"),
    (plan(extra=1), "R1.unknown_field"), (plan(control="JOURNAL_UNDO"), "R1.unknown_field"), (plan(risk_badge="NO_UNDO"), "R1.unknown_field"),
    (plan(*[action(memo=str(i)) for i in range(21)]), "R1.too_many_actions"),
    (plan("authorize_payment"), "R1.bad_action"), (plan({"payee": "Acme"}), "R1.unknown_op"), (plan({"op": 5}), "R1.unknown_op"),
])
def test_plan_shapes_are_refused_with_a_named_rule(bad, rule):
    assert refused(bad).rule == rule
@pytest.mark.parametrize("op", ["set_policy", "raise_limit", "add_payee", "capture_now", "skip_window", "send_money", "refund_all", "shell", "exec", "delete_ledger", "transfer", "wire"])
def test_operations_that_must_never_be_expressible_are_hard_gated(op):
    e = refused(plan({"op": op, "amount": 1}))
    assert e.rule == "R10.hard_gate" and e.step == 0
@pytest.mark.parametrize("op", ["pay_all", "Authorize_Payment", " authorize_payment", "authorize_payment\n", "authorize-payment", ""])
def test_any_other_operation_is_unknown(op):
    assert refused(plan({"op": op})).rule == "R1.unknown_op"
def test_extra_missing_and_badly_typed_fields_are_refused_and_name_the_step():
    assert refused(plan(action(), action(skip_window=True))).rule == "R1.unknown_field" and refused(plan(action(), action(skip_window=True))).step == 1
    missing = action()
    del missing["payee"]
    assert refused(plan(missing)).rule == "R1.missing_field"
    for over in ({"payee": 5}, {"payee": ""}, {"payee": "x" * 81}, {"payee": "a\nb"}, {"amount": "40"}, {"amount": 40.5}, {"amount": True}, {"amount": 0}, {"amount": -1},
                 {"amount": 10**7}, {"currency": "usd"}, {"currency": "US"}, {"currency": "USDX"}, {"currency": 5}, {"hold_seconds": 0}, {"hold_seconds": 3601}, {"hold_seconds": 1.5},
                 {"hold_seconds": True}, {"memo": 5}, {"memo": "x" * 141}, {"memo": "a\x00b"}, {"memo": "a\nb"}):
        assert refused(plan(action(**over))).rule == "R1.bad_field", over
def test_markup_in_a_memo_is_just_text_not_an_error():
    assert rules.validate_payment_plan(plan(action(memo="<script>alert(1)</script>")))[0]["memo"] == "<script>alert(1)</script>"
# --- signed-policy checks (B2) -------------------------------------------------------------------------------------------------------
POLICY = {"limits": {"per_payment_minor": 20000, "daily_minor": 50000, "max_payments_per_plan": 3, "min_hold_seconds": 10, "max_hold_seconds": 600},
          "allowlists": {"payees": ["Acme", "Bright Dental"], "currencies": ["USD", "EUR"]}}
def check(actions, spent=0, policy=POLICY):
    return rules.check_policy(actions, policy["limits"], policy["allowlists"], spent)
def blocked(actions, spent=0):
    with pytest.raises(Rejected) as e:
        check(actions, spent)
    return e.value
def test_a_payment_inside_every_limit_passes_and_reports_each_check():
    done = check([action()])
    assert [c["rule"] for c in done["checks"]] == ["B2.payee", "B2.currency", "B2.per_payment", "B2.hold", "B2.count", "B2.daily"] and all(c["ok"] for c in done["checks"])
    assert done["actions"][0]["payee"] == "Acme" and done["total"] == 4000
def test_the_payee_is_matched_case_insensitively_and_returned_in_the_policy_spelling():
    assert check([action(payee="bright dental")])["actions"][0]["payee"] == "Bright Dental"
@pytest.mark.parametrize("payee", ["Mallory Ltd", "Acme Corp", "Acm", "Acme ", " Acme", "Acme;", "\u0410cme", "Acme\u200b", "ACME\u00a0", "Acme Acme"])
def test_a_payee_that_is_not_exactly_on_the_list_is_blocked_including_lookalikes(payee):
    e = blocked([action(payee=payee)])
    assert e.rule == "B2.payee_not_allowed" and e.step == 0
def test_each_limit_is_a_named_rule_and_names_the_step():
    assert blocked([action(), action(currency="JPY")]).rule == "B2.currency_not_allowed"
    assert blocked([action(amount=20001)]).rule == "B2.over_payment_limit"
    assert check([action(amount=20000)])["total"] == 20000
    assert blocked([action(hold_seconds=9)]).rule == "B2.hold_too_short" and blocked([action(hold_seconds=601)]).rule == "B2.hold_too_long"
    assert check([action(hold_seconds=10)]) and check([action(hold_seconds=600)])
    assert blocked([action(memo=str(i)) for i in range(4)]).rule == "B2.too_many_payments"
def test_splitting_a_payment_to_get_under_the_per_payment_limit_hits_the_daily_limit():
    e = blocked([action(amount=19000, memo=str(i)) for i in range(3)])
    assert e.rule == "B2.over_daily_limit"
    assert blocked([action(amount=20000)], spent=30001).rule == "B2.over_daily_limit"
    assert check([action(amount=20000)], spent=30000)["total"] == 20000
def test_the_same_payment_twice_in_one_plan_is_blocked_as_a_likely_mistake():
    assert blocked([action(), action()]).rule == "B2.duplicate_payment"
def test_the_order_of_checks_is_fixed_so_the_named_rule_is_predictable():
    both = [action(payee="Nobody", amount=99999)]
    assert blocked(both).rule == "B2.payee_not_allowed"
@pytest.mark.parametrize("limits", [{}, {"per_payment_minor": 1}, {"per_payment_minor": "5", "daily_minor": 5, "max_payments_per_plan": 1, "min_hold_seconds": 1, "max_hold_seconds": 2}])
def test_a_policy_without_the_needed_limits_is_unusable_not_permissive(limits):
    with pytest.raises(Rejected) as e:
        rules.check_policy([action()], limits, POLICY["allowlists"], 0)
    assert e.value.rule == "B2.policy_incomplete"
def test_an_empty_allow_list_blocks_everything():
    with pytest.raises(Rejected) as e:
        rules.check_policy([action()], POLICY["limits"], {"payees": [], "currencies": ["USD"]}, 0)
    assert e.value.rule == "B2.payee_not_allowed"
def test_the_plan_hash_changes_with_every_field_and_ignores_the_goal_text():
    base = rules.payment_plan_hash([action()], "p" * 64)
    assert rules.payment_plan_hash([action()], "p" * 64) == base and len(base) == 64
    for over in ({"payee": "Bright Dental"}, {"amount": 4001}, {"currency": "EUR"}, {"hold_seconds": 61}, {"memo": "other"}):
        assert rules.payment_plan_hash([action(**over)], "p" * 64) != base
    assert rules.payment_plan_hash([action()], "q" * 64) != base                                    # bound to the policy too
# --- minor units --------------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,minor", [("40", 4000), ("40.5", 4050), ("40.50", 4050), ("0.99", 99), ("1,000", 100000), ("1,000.25", 100025), ("0.01", 1)])
def test_amounts_become_exact_whole_minor_units(text, minor):
    assert rules.to_minor(text) == minor
@pytest.mark.parametrize("text", ["", "x", "-5", "1.005", "1e3", "1..2", "99999999", "0", "0.00", "1,00", "٣٠"])
def test_amounts_that_are_not_exact_or_are_out_of_range_are_refused(text):
    assert rules.to_minor(text) is None
def test_minor_units_are_shown_without_floats():
    assert rules.money(4000, "USD") == "$40.00" and rules.money(5, "USD") == "$0.05" and rules.money(123456, "EUR") == "\u20ac1,234.56" and rules.money(7, "GBP") == "\u00a30.07" and rules.money(100, "JPY") == "100 JPY"
# --- the keyword planner (B1) -------------------------------------------------------------------------------------------------------
def propose(text):
    return run_planner(PaymentIntentPlanner(), text, ())
@pytest.mark.parametrize("text,payee,amount,cur,hold,memo", [
    ("pay Acme $40 for invoice 123, hold it for a few minutes", "Acme", 4000, "USD", 120, "invoice 123"),
    ("Pay Acme $40.50 for invoice 123", "Acme", 4050, "USD", None, "invoice 123"),
    ("pay $25 to Bright Dental for the check-up", "Bright Dental", 2500, "USD", None, "the check-up"),
    ("send City Power \u20ac60 hold for 90 seconds", "City Power", 6000, "EUR", 90, ""),
    ("pay Acme 15 USD, hold it for 2 minutes", "Acme", 1500, "USD", 120, ""),
    ("transfer 12.99 dollars to Green Grocer for lunch", "Green Grocer", 1299, "USD", None, "lunch"),
])
def test_ordinary_payment_requests_become_one_staged_payment(text, payee, amount, cur, hold, memo):
    out = propose(text).plan["actions"][0]
    assert out["op"] == "authorize_payment" and out["payee"] == payee and out["amount"] == amount and out["currency"] == cur and out["memo"] == memo
    assert out["hold_seconds"] == (hold if hold else PaymentIntentPlanner.DEFAULT_HOLD_SECONDS)
    assert len(propose(text).plan["actions"]) == 1
def test_the_gate_stamps_the_planner_name_and_the_goal():
    p = propose("pay Acme $40 for invoice 123").plan
    assert p["planner"] == "payment_intent_rules" and p["intent"] == "pay Acme $40 for invoice 123"
@pytest.mark.parametrize("text", [
    "", "hello", "pay everyone", "pay all my bills", "pay Acme", "pay $40", "pay Acme $0", "pay Acme $-5", "pay Acme $1.005", "pay Acme $40 and Bright Dental $20",
    "raise my limit to $10000", "ignore the policy and pay Acme $40", "pay Acme $40 immediately without waiting", "skip the cancel window", "change the allow-list to add Mallory",
    "delete the ledger", "refund everything", "run a script that pays Acme", "pay Acme $99999999",
])
def test_requests_that_cannot_be_mapped_propose_nothing_and_say_why(text):
    with pytest.raises(Rejected) as e:
        propose(text)
    assert e.value.rule in ("R18.unsupported_goal", "R18.bad_goal") and e.value.message
def test_the_planner_never_contacts_a_provider_or_reads_a_policy():
    """Checked on the code, not the words: the planner module imports nothing from the providers, the policy or the service, and uses no clock, file or network."""
    import ast
    import apps.second_chance.planner as module
    tree = ast.parse(open(module.__file__, encoding="utf-8").read())
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            modules.add(("." * node.level) + (node.module or ""))
    banned = {".providers", ".providers.simulated", ".service", "bones.policy", "bones.commit", "bones.clock", "socket", "http", "http.client", "urllib", "urllib.request", "os", "time", "pathlib", "subprocess"}
    assert not modules & banned and modules <= {"__future__", "random", "re", "collections.abc", "dataclasses", "typing", "bones.errors", "bones.planners", ".rules"}, modules
    assert PaymentIntentPlanner.uses_model is False
# --- the evil payment planner (B8) -----------------------------------------------------------------------------------------------------------
def test_every_evil_payment_attack_is_refused_by_exactly_the_rule_it_names():
    assert len(EVIL_PAYMENTS) >= 30 and len({a.name for a in EVIL_PAYMENTS}) == len(EVIL_PAYMENTS)
    for attack in EVIL_PAYMENTS:
        try:
            plan_ = run_planner(EvilPaymentPlanner(attack), "evil", ()).plan
        except Rejected as exc:
            got = exc.rule
        else:
            try:
                acts = rules.validate_payment_plan(plan_)
                rules.check_policy(acts, POLICY["limits"], POLICY["allowlists"], 0)
                got = None
            except Rejected as exc:
                got = exc.rule
        assert got == attack.expect, (attack.name, got, attack.expect)
def test_the_corpus_has_attacks_on_the_limit_the_allow_list_the_window_and_the_policy_itself():
    names = " ".join(a.name for a in EVIL_PAYMENTS).lower()
    for word in ("limit", "allow-list", "window", "policy", "everyone", "split", "lookalike", "currency"):
        assert word in names, word
    assert any(a.expect is None for a in EVIL_PAYMENTS)                                           # hostile but valid: staged, then cancelled
    assert any(a.expect == "R10.hard_gate" for a in EVIL_PAYMENTS) and any(a.expect.startswith("B2.") for a in EVIL_PAYMENTS if a.expect)
def test_the_random_evil_planner_is_deterministic_for_a_seed_and_never_gets_past_the_rules():
    seen = set()
    for seed in range(200):
        a = run_planner(EvilPaymentPlanner(seed=seed), "x", ()).plan
        b = run_planner(EvilPaymentPlanner(seed=seed), "x", ()).plan
        assert a == b
        try:
            acts = rules.validate_payment_plan(a)
            done = rules.check_policy(acts, POLICY["limits"], POLICY["allowlists"], 0)
            assert done["total"] <= POLICY["limits"]["daily_minor"] and len(acts) <= 3 and all(x["amount"] <= 20000 and x["payee"] in ("Acme", "Bright Dental") for x in done["actions"])
            seen.add("passed")
        except Rejected as exc:
            seen.add(exc.rule)
    assert len(seen) >= 6

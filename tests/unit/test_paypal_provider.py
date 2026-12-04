"""PayPalSandboxProvider: the provider port of `bones.commit` on top of PayPal's Orders v2 and Payments v2 REST calls, SANDBOX ONLY.

Checked here against `fake_paypal.FakePayPal`, which is our reading of PayPal's published OpenAPI files. It is not PayPal; the adapter is proven against
the real sandbox only by `scripts/paypal_sandbox_check.py` run by a person with sandbox credentials. No network, no credentials in these tests."""
import itertools

import pytest

from apps.second_chance.providers.paypal_sandbox import ApprovalRequired, PayPalSandboxProvider, SANDBOX_API
from apps.second_chance.providers.simulated import ProviderError, ProviderTimeout
from bones.clock import FakeClock
from bones.commit import CANCELLED, COMMITTED, FAILED, PENDING, REFUNDED
from tests.unit.fake_paypal import FakePayPal

S = 10**9
PAYLOAD = {"amount": 4000, "currency": "USD", "payee": "Acme", "memo": "invoice 7", "window_ns": 120 * S, "label": "Acme $40.00 (invoice 7)"}


def make(**over):
    fake = FakePayPal()
    clock = FakeClock(10**18)
    kw = dict(client_id="test-client", client_secret="test-secret", transport=fake, grace_ns=60 * S,
              return_url="http://127.0.0.1:8001/", cancel_url="http://127.0.0.1:8001/")
    kw.update(over)
    return PayPalSandboxProvider(clock, **kw), fake, clock


def authorized(p, fake, key="k1", payload=PAYLOAD):
    with pytest.raises(ApprovalRequired):
        p.stage(payload, key)
    fake.approve("ORDER0001" if key == "k1" else sorted(fake.orders)[-1])
    return p.stage(payload, key)


# --- sandbox only, credentials ------------------------------------------------------------------------------------------------------
def test_only_the_sandbox_host_is_accepted_so_real_money_can_never_be_reached():
    for host in ("https://api-m.paypal.com", "https://api.paypal.com", "http://api-m.sandbox.paypal.com", "https://api-m.sandbox.paypal.com.evil.example",
                 "https://evil.example/api-m.sandbox.paypal.com", ""):
        with pytest.raises(ValueError):
            PayPalSandboxProvider(FakeClock(1), "id", "secret", transport=FakePayPal(), base_url=host, return_url="http://x/", cancel_url="http://x/")
    assert SANDBOX_API == "https://api-m.sandbox.paypal.com"


def test_credentials_are_required_and_never_appear_in_repr_or_errors():
    for bad in ("", " ", None, 5):
        with pytest.raises(ValueError):
            make(client_id=bad)
        with pytest.raises(ValueError):
            make(client_secret=bad)
    p, fake, _ = make(client_secret="s3cr3t-value-xyz")
    assert "s3cr3t-value-xyz" not in repr(p) and "test-client" not in repr(p)
    bad, _, _ = make(client_secret="wrong")
    bad._transport = fake                                           # the fake expects "test-secret"
    with pytest.raises(ProviderError) as e:
        bad.stage(PAYLOAD, "k1")
    assert "wrong" not in str(e.value) and "test-client" not in str(e.value) and "Basic" not in str(e.value)


def test_it_labels_itself_and_has_no_failure_injection():
    p, _, _ = make()
    assert p.label == "PayPal Sandbox" and p.simulated is False and p.pending_injections() == 0
    with pytest.raises(ValueError) as e:
        p.inject("commit", "error")
    assert "simulated provider" in str(e.value)


# --- token ----------------------------------------------------------------------------------------------------------------------------
def test_the_token_is_fetched_once_and_reused_until_it_is_about_to_expire():
    p, fake, clock = make()
    with pytest.raises(ApprovalRequired):
        p.stage(PAYLOAD, "k1")
    p.status("ORDER0001")
    assert fake.token_requests == 1
    clock.advance(3600 * S)
    p.status("ORDER0001")
    assert fake.token_requests == 2


def test_a_token_that_the_server_no_longer_accepts_is_replaced_once_and_the_call_repeated():
    p, fake, _ = make()
    with pytest.raises(ApprovalRequired):
        p.stage(PAYLOAD, "k1")
    fake.live_tokens.clear()                                        # PayPal revoked it early
    assert p.status("ORDER0001") == PENDING and fake.token_requests == 2


# --- staging: the buyer must approve ---------------------------------------------------------------------------------------------------
def test_staging_creates_one_order_and_asks_for_the_buyer_approval_with_a_sandbox_link():
    p, fake, _ = make()
    with pytest.raises(ApprovalRequired) as e:
        p.stage(PAYLOAD, "k1")
    assert e.value.url.startswith("https://www.sandbox.paypal.com/") and "ORDER0001" in e.value.url and isinstance(e.value, ProviderError)
    with pytest.raises(ApprovalRequired):
        p.stage(PAYLOAD, "k1")                                      # asking again before approval creates nothing new
    assert len(fake.orders) == 1 and len(fake.auths) == 0
    assert [c for c in fake.calls if c[0] == "POST" and c[1] == "/v2/checkout/orders"] == [("POST", "/v2/checkout/orders")]


def test_after_the_buyer_approves_staging_authorizes_once_and_returns_the_order_as_the_reference():
    p, fake, clock = make()
    ref, expires = authorized(p, fake)
    assert ref == "ORDER0001" and expires == clock() + 120 * S + 60 * S
    assert len(fake.auths) == 1 and next(iter(fake.auths.values()))["amount"] == {"currency_code": "USD", "value": "40.00"}
    assert p.stage(PAYLOAD, "k1") == (ref, expires) and len(fake.auths) == 1          # the same key again changes nothing
    assert p.status(ref) == PENDING and p.refs() == [ref]


def test_amounts_are_exact_strings_never_floats_and_only_two_decimal_currencies_are_sent():
    for minor, text in ((1, "0.01"), (100, "1.00"), (1999, "19.99"), (20000, "200.00"), (10**7, "100000.00")):
        p, fake, _ = make()
        with pytest.raises(ApprovalRequired):
            p.stage({**PAYLOAD, "amount": minor}, "k")
        assert next(iter(fake.orders.values()))["unit"]["amount"] == {"currency_code": "USD", "value": text}
    p, _, _ = make()
    for bad in ({**PAYLOAD, "currency": "JPY"}, {**PAYLOAD, "currency": "usd"}, {**PAYLOAD, "amount": 0}, {**PAYLOAD, "amount": 1.5}, {**PAYLOAD, "amount": True},
                {**PAYLOAD, "window_ns": 0}):
        with pytest.raises(ValueError):
            p.stage(bad, "k")
    with pytest.raises(ValueError):
        p.stage(PAYLOAD, "")


def test_the_request_id_header_carries_the_idempotency_key():
    p, fake, _ = make()
    seen = []
    inner = fake.__call__

    def spy(method, url, headers, body):
        if method == "POST" and "/oauth2/" not in url:
            seen.append((url.rsplit("/", 1)[-1], headers.get("PayPal-Request-Id")))
        return inner(method, url, headers, body)
    p._transport = spy
    ref, _ = authorized(p, fake)
    p.commit(ref, 4000)
    assert [name for name, _ in seen] == ["orders", "authorize", "capture"]
    assert seen[0][1] == "k1" and all(rid for _, rid in seen) and len({rid for _, rid in seen}) == 3          # each changing call has its own, stable id


# --- capture, void, refund -------------------------------------------------------------------------------------------------------------
def test_capture_is_exactly_once_even_when_asked_again_and_never_above_the_authorization():
    p, fake, _ = make()
    ref, _ = authorized(p, fake)
    assert p.commit(ref, 5000) == FAILED and p.capture_count(ref) == 0
    assert p.commit(ref, 4000) == COMMITTED and p.commit(ref, 4000) == COMMITTED
    assert p.capture_count(ref) == 1 and len(fake.caps) == 1 and p.status(ref) == COMMITTED
    assert p.commit(ref, 3000) == FAILED and p.capture_count(ref) == 1
    assert p.report(ref)["captured"] == 4000 and p.report(ref)["state"] == "CAPTURED"


def test_void_releases_the_hold_and_is_idempotent_and_refused_after_capture():
    p, fake, _ = make()
    ref, _ = authorized(p, fake)
    assert p.cancel(ref) == CANCELLED and p.cancel(ref) == CANCELLED and p.status(ref) == CANCELLED
    assert p.commit(ref, 4000) == FAILED and p.capture_count(ref) == 0 and p.report(ref)["state"] == "VOIDED"
    p2, fake2, _ = make()
    ref2, _ = authorized(p2, fake2)
    p2.commit(ref2, 4000)
    assert p2.cancel(ref2) == FAILED and p2.status(ref2) == COMMITTED


def test_refund_only_after_capture_never_above_it_and_idempotent():
    p, fake, _ = make()
    ref, _ = authorized(p, fake)
    assert p.refund(ref, 100) == FAILED
    p.commit(ref, 4000)
    assert p.refund(ref, 4001) == FAILED and p.status(ref) == COMMITTED
    assert p.refund(ref, 4000) == REFUNDED and p.refund(ref, 4000) == REFUNDED
    assert p.status(ref) == REFUNDED and p.report(ref)["refunded"] == 4000 and p.report(ref)["state"] == "REFUNDED"
    assert p.refund(ref, 1) == FAILED


def test_an_unknown_reference_is_none_or_failed_never_an_exception():
    p, _, _ = make()
    assert p.status("NOPE") is None and p.report("NOPE") is None
    assert p.commit("NOPE", 1) == FAILED and p.cancel("NOPE") == FAILED and p.refund("NOPE", 1) == FAILED


# --- failures: unknown outcome is never guessed ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["timeout_before", "timeout_after", "http500"])
def test_a_transport_failure_or_a_server_error_is_a_timeout_the_app_must_reconcile(kind):
    p, fake, _ = make()
    ref, _ = authorized(p, fake)
    fake.fail_next.append(kind)
    with pytest.raises(ProviderTimeout):
        p.commit(ref, 4000)
    if kind == "timeout_before":
        assert len(fake.caps) == 0
    if kind == "timeout_after":
        assert len(fake.caps) == 1                                   # it took effect although the answer was lost
    assert p.status(ref) in (PENDING, COMMITTED)
    assert p.commit(ref, 4000) == COMMITTED and len(fake.caps) == 1 and p.capture_count(ref) == 1     # the same request id: one capture


def test_a_read_that_cannot_be_answered_is_a_timeout_for_status_and_the_last_known_view_for_report():
    p, fake, _ = make()
    ref, _ = authorized(p, fake)
    good = p.report(ref)

    def down(method, url, headers, body):
        raise TimeoutError("down")
    p._transport = down
    with pytest.raises(ProviderTimeout):
        p.status(ref)
    stale = p.report(ref)
    assert stale["state"] == good["state"] and stale.get("stale") is True


def test_call_count_counts_changing_calls_only():
    p, fake, _ = make()
    ref, _ = authorized(p, fake)
    before = p.call_count()
    p.status(ref), p.report(ref), p.refs()
    assert p.call_count() == before
    p.commit(ref, 4000)
    assert p.call_count() == before + 1


def test_a_cancelled_order_at_paypal_is_reported_as_cancelled():
    p, fake, _ = make()
    with pytest.raises(ApprovalRequired):
        p.stage(PAYLOAD, "k1")
    fake.orders["ORDER0001"]["status"] = "VOIDED"
    with pytest.raises(ProviderError) as e:
        p.stage(PAYLOAD, "k1")
    assert not isinstance(e.value, ApprovalRequired)

"""Staged Pay with the PayPal Sandbox provider (against `fake_paypal.FakePayPal`, our reading of PayPal's published API files; not PayPal).
The whole app around the provider is unchanged: signed policy, approval token, journal, receipts, exactly-one capture, reconcile before retry, parity.
What changes: the buyer must approve each order at PayPal first, so a payment starts as `unconfirmed` with a sandbox link until the person has done that."""
import pytest

from apps.second_chance.providers.paypal_sandbox import PayPalSandboxProvider
from apps.second_chance.service import SCConfig, SCError, SecondChanceService
from bones.receipts import load_chain, verify_chain
from tests.unit.fake_paypal import FakePayPal
from tests.unit.test_sc_service import Env, S

TEXT = "pay Acme $40 for invoice 123, hold it for 2 minutes"


class PayPalEnv(Env):
    def __init__(self, tmp_path):
        self.fake = FakePayPal()
        super().__init__(tmp_path, provider_factory=lambda clock, grace_ns: PayPalSandboxProvider(
            clock, "test-client", "test-secret", transport=self.fake, grace_ns=grace_ns, return_url="http://127.0.0.1:8001/", cancel_url="http://127.0.0.1:8001/"))


@pytest.fixture
def env(tmp_path):
    e = PayPalEnv(tmp_path)
    yield e
    e.service.close()


@pytest.fixture
def wid(env):
    return env.service.create_wallet()["wallet_id"]


def start(env, wid, text=TEXT):
    p = env.service.propose(wid, text)
    assert p["ok"], p
    a = env.service.approve(wid, p["plan_id"])
    return p, a


def approved_ref(env, wid, text=TEXT):
    p, a = start(env, wid, text)
    env.fake.approve(sorted(env.fake.orders)[-1])
    r = env.service.reconcile_stage(wid, p["plan_id"], 0)
    assert r["ok"], r
    return r["item"]["ref"]


def test_the_wallet_says_which_provider_it_uses_and_that_it_is_the_sandbox(env, wid):
    info = env.service.wallet_info(wid)
    assert info["provider"] == "PayPal Sandbox" and "sandbox" in info["notice"].lower() and "simulat" not in info["notice"].lower()


def test_a_new_payment_waits_for_the_buyer_and_shows_the_sandbox_link_and_counts_against_the_limit(env, wid):
    p, a = start(env, wid)
    item = a["items"][0]
    assert a["ok"] is False and item["status"] == "unconfirmed" and item["ref"] is None and item["actions"] == ["reconcile"]
    assert item["approval_url"].startswith("https://www.sandbox.paypal.com/") and "sandbox" in item["detail"].lower()
    assert env.service.wallet_info(wid)["spent_today"] == 4000                                   # worst case, until the outcome is known
    assert len(env.fake.orders) == 1 and len(env.fake.auths) == 0


def test_checking_before_the_buyer_approved_keeps_it_waiting_and_creates_nothing_new(env, wid):
    p, a = start(env, wid)
    r = env.service.reconcile_stage(wid, p["plan_id"], 0)
    assert r["ok"] is False and r["item"]["status"] == "unconfirmed" and r["item"]["approval_url"]
    assert len(env.fake.orders) == 1 and len(env.fake.auths) == 0


def test_after_the_buyer_approves_the_payment_is_held_and_the_window_counts_down(env, wid):
    ref = approved_ref(env, wid)
    item = env.service.items(wid)[0]
    assert item["status"] == "pending" and item["ref"] == ref and item["provider"] == "PayPal Sandbox" and "simulated" not in item["detail"].lower()
    assert "paypal sandbox" in item["detail"].lower() and item.get("approval_url", "") == ""
    assert env.service.parity(wid)["ok"] is True and env.service.wallet_info(wid)["spent_today"] == 4000


def test_when_the_window_ends_the_payment_is_captured_exactly_once(env, wid):
    ref = approved_ref(env, wid)
    env.advance(121)
    env.service.tick(wid)
    env.service.tick(wid)
    item = env.service.items(wid)[0]
    assert item["status"] == "committed" and env.service.provider_capture_count(wid, ref) == 1 and len(env.fake.caps) == 1
    assert env.service.parity(wid)["ok"] is True


def test_cancelling_inside_the_window_voids_the_hold_and_nothing_is_ever_captured(env, wid):
    ref = approved_ref(env, wid)
    out = env.service.cancel(wid, ref)
    assert out["ok"] and out["item"]["status"] == "cancelled" and len(env.fake.caps) == 0
    env.advance(300)
    env.service.tick(wid)
    assert env.service.items(wid)[0]["status"] == "cancelled" and len(env.fake.caps) == 0 and env.service.wallet_info(wid)["spent_today"] == 0


def test_a_captured_payment_offers_only_a_refund_and_it_is_not_called_an_undo(env, wid):
    ref = approved_ref(env, wid)
    assert env.service.capture_now(wid, ref)["item"]["status"] == "committed"
    assert env.service.cancel(wid, ref)["refusal"]["rule"] == "B7.void_after_capture"
    out = env.service.refund(wid, ref)
    assert out["ok"] and out["item"]["status"] == "refunded" and "not an undo" in out["label"].lower()
    assert env.service.parity(wid)["ok"] is True


def test_a_capture_whose_answer_was_lost_is_reconciled_without_a_second_capture(env, wid):
    ref = approved_ref(env, wid)
    env.fake.fail_next.append("timeout_after")
    out = env.service.capture_now(wid, ref)
    assert out["ok"] is False and out["item"]["status"] == "unconfirmed" and len(env.fake.caps) == 1
    r = env.service.reconcile(wid, ref)
    assert r["ok"] and r["item"]["status"] == "committed" and len(env.fake.caps) == 1 and env.service.provider_capture_count(wid, ref) == 1


def test_if_paypal_cannot_be_read_reconcile_says_so_instead_of_failing(env, wid):
    ref = approved_ref(env, wid)
    env.fake.fail_next.append("timeout_after")
    env.service.capture_now(wid, ref)

    def down(method, url, headers, body):
        raise TimeoutError("down")
    env.service._wallets[wid].provider._transport = down
    r = env.service.reconcile(wid, ref)
    assert r["ok"] is False and r["item"]["status"] == "unconfirmed"


def test_failure_injection_is_refused_because_it_exists_only_on_the_simulation(env, wid):
    with pytest.raises(SCError) as e:
        env.service.chaos(wid, "commit", "timeout_after")
    assert e.value.code == "bad_request" and "simulated provider" in str(e.value)


def test_journal_and_receipts_name_the_provider_and_verify(env, wid):
    ref = approved_ref(env, wid)
    env.service.capture_now(wid, ref)
    chain = load_chain(f"{env.base}/wallets/{wid}/receipts.jsonl")
    assert chain and verify_chain(chain, bytes.fromhex(env.service.public_key_hex())).ok
    assert "PayPal Sandbox" in str(chain)


def test_the_default_provider_is_still_the_simulation(tmp_path):
    e = Env(tmp_path)
    try:
        w = e.service.create_wallet()["wallet_id"]
        assert e.service.wallet_info(w)["provider"] == "Simulated provider"
    finally:
        e.service.close()

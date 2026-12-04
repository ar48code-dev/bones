"""scripts/paypal_sandbox_check.py: the owner's live check against the real PayPal sandbox. Here it runs against the fake only, to prove the script's own logic:
it reports every step, exits 0 only when all pass, names a failure, and never prints a credential."""
import importlib.util
import io
import os
import subprocess
import sys

from apps.second_chance.providers.paypal_sandbox import PayPalSandboxProvider
from bones.clock import FakeClock
from tests.unit.fake_paypal import FakePayPal

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(REPO, "scripts", "paypal_sandbox_check.py")


def load():
    spec = importlib.util.spec_from_file_location("paypal_sandbox_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def provider(fake):
    return PayPalSandboxProvider(FakeClock(10**18), "test-client", "test-secret", transport=fake)


class Buyer:
    """The person who approves in the browser: here, approves every order as soon as the script waits."""
    def __init__(self, fake):
        self.fake = fake

    def __call__(self, seconds):
        for oid, order in self.fake.orders.items():
            if order["status"] == "PAYER_ACTION_REQUIRED":
                self.fake.approve(oid)


def test_every_check_passes_against_a_provider_that_behaves_and_the_exit_code_is_zero():
    fake = FakePayPal()
    out = io.StringIO()
    assert load().run(provider(fake), out, sleep=Buyer(fake)) == 0
    text = out.getvalue()
    assert "FAIL" not in text and text.count("PASS") == 14 and "14 of 14 checks passed." in text and "sandbox.paypal.com/checkoutnow" in text
    assert len(fake.caps) == 1 and len(fake.auths) == 2


def test_a_broken_provider_is_reported_by_name_and_the_exit_code_is_one():
    fake = FakePayPal()
    p = provider(fake)
    real_commit = p.commit
    calls = []

    def lying_commit(ref, amount):
        calls.append(amount)
        return real_commit(ref, amount) if amount != 50 else "committed"          # accepts a capture of another amount
    p.commit = lying_commit
    out = io.StringIO()
    assert load().run(p, out, sleep=Buyer(fake)) == 1
    assert "FAIL  a capture of another amount is refused" in out.getvalue() and "FAILED: a capture of another amount is refused" in out.getvalue()


def test_a_buyer_who_never_approves_gives_up_and_says_which_check_failed():
    fake = FakePayPal()
    out = io.StringIO()
    code = load().run(provider(fake), out, sleep=lambda s: None, patience=3)
    assert code == 1 and "FAIL  the buyer approval was seen and the order was authorized" in out.getvalue()


def test_paypal_not_reachable_is_exit_two_not_a_failure_of_the_checks():
    def down(method, url, headers, body):
        raise TimeoutError("down")
    out = io.StringIO()
    assert load().run(PayPalSandboxProvider(FakeClock(1), "id", "secret", transport=down), out, sleep=lambda s: None) == 2
    assert "could not be completed" in out.getvalue()


def test_without_credentials_the_script_stops_and_prints_no_value():
    env = {k: v for k, v in os.environ.items() if not k.startswith("PAYPAL_")}
    r = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 2 and "PAYPAL_CLIENT_ID" in r.stderr and "PAYPAL_CLIENT_SECRET" in r.stderr
    env["PAYPAL_CLIENT_ID"] = "id-VALUE-9"
    r = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True, env=env, timeout=30)
    assert r.returncode == 2 and "PAYPAL_CLIENT_SECRET" in r.stderr and "id-VALUE-9" not in r.stderr + r.stdout and "PAYPAL_CLIENT_ID" not in r.stderr

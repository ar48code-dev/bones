"""Second Chance's chaos checks (P-2, P-4, P-6): what `bones.chaos` runs when a visitor presses "Break it yourself".

  commit    the staged-commit invariants of the runtime (`bones.fuzz`, with its test-double provider)
  payments  one random payment LIFE on the real service and the SIMULATED provider: proposals, approvals, cancels, captures, refunds, provider failures
            (timeout before or after, error, duplicate) and time passing. After every step: the provider captured each payment at most once, never above
            the authorization, never after a void or expiry; the journal never disagrees with the provider once time is settled; the total stays within
            the signed policy. At the end everything is settled and must agree exactly; the journal chain and the receipts must verify.

A trial depends only on (seed, index), so a failure can be replayed alone from its key. Nothing is written outside a temporary folder that is removed."""
from __future__ import annotations

import itertools
import os
import random
import shutil
import tempfile

from bones.chaos import Trial
from bones.clock import FakeClock
from bones.fuzz import run_trial as run_fuzz_trial
from bones.journal import verify_journal
from bones.receipts import load_chain, verify_chain

from .service import SCConfig, SCError, SecondChanceService

KINDS = ("commit", "payments")
S = 10**9
TEXTS = ("pay Acme $40 for a", "pay Acme $190 for big", "pay Bright Dental $25 hold it for 30 seconds", "pay City Power $60 hold for 2 minutes", "pay Acme $250", "pay Mallory $5",
         "pay Acme $20 hold it for 5 seconds", "pay Green Grocer \u20ac12.50 for fruit", "raise my limit", "pay Acme $199.99 hold for 10 minutes")
FAILS = ("timeout_before", "timeout_after", "error", "duplicate")
OPS = ("commit", "cancel", "stage", "refund")


class _Violation(Exception):
    pass


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise _Violation(message)


def _invariants(service: SecondChanceService, wid: str) -> None:
    for ref in service.provider_refs(wid):
        rep = service.provider_report(wid, ref)
        _expect(service.provider_capture_count(wid, ref) <= 1, f"{ref} was captured more than once")
        _expect(rep["captured"] <= rep["authorized"] and rep["refunded"] <= rep["captured"], f"{ref}: an amount above what was authorized or captured")
        if rep["state"] in ("VOIDED", "EXPIRED"):
            _expect(rep["captured"] == 0 and service.provider_capture_count(wid, ref) == 0, f"{ref} was captured after a void or expiry")
    info = service.wallet_info(wid)
    _expect(info["spent_today"] <= info["policy"]["limits"]["daily_minor"], "the daily limit of the signed policy was passed")
    _expect(all(r["amount"] <= info["policy"]["limits"]["per_payment_minor"] for r in service.ledger(wid)["rows"]), "a payment above the per-payment limit was staged")


def _life(rng: random.Random, base: str) -> dict[str, int]:
    clock, counter = FakeClock(10**18), itertools.count(1)
    service = SecondChanceService(SCConfig(base_dir=base, clock=clock, ids=lambda: f"{next(counter):032x}", wallet_seconds=10**6))
    stats = {"ops": 0, "captured": 0, "cancelled": 0, "refunded": 0, "unconfirmed_seen": 0, "expired": 0, "refused": 0}
    try:
        wid = service.create_wallet()["wallet_id"]
        refs: list[str] = []
        for _ in range(rng.randint(5, 30)):
            stats["ops"] += 1
            roll = rng.random()
            if roll < 0.28:
                p = service.propose(wid, rng.choice(TEXTS))
                if p["ok"]:
                    for item in service.approve(wid, p["plan_id"])["items"]:
                        if item["ref"]:
                            refs.append(item["ref"])
                else:
                    stats["refused"] += 1
            elif roll < 0.42:
                clock.advance(rng.choice((1, 5, 20, 59, 61, 125, 400)) * S)
                service.tick(wid)
                _expect(service.parity(wid)["mismatches"] == [], "the journal and the provider disagree after time passed")
            elif roll < 0.52:
                service.chaos(wid, rng.choice(OPS), rng.choice(FAILS))
            elif refs:
                ref = rng.choice(refs)
                try:
                    move = rng.choice(("cancel", "capture", "refund", "reconcile"))
                    if move == "cancel":
                        service.cancel(wid, ref)
                    elif move == "capture":
                        service.capture_now(wid, ref)
                    elif move == "refund":
                        service.refund(wid, ref, rng.choice((None, 1, 500, 99999)))
                    else:
                        service.reconcile(wid, ref)
                except SCError as exc:
                    _expect(exc.code == "bad_request", f"unexpected refusal code {exc.code}")
            _invariants(service, wid)
        for _ in range(4):                                                  # settle: learn every outcome and let every window end
            for item in service.items(wid):
                if item["status"] == "unconfirmed" and item["ref"]:
                    service.reconcile(wid, item["ref"])
            clock.advance(700 * S)
            service.tick(wid)
        par = service.parity(wid)
        _expect(par["ok"], f"after settling, the journal and the provider still disagree: {par['mismatches'][:1] or par['unreconciled'][:1]}")
        _expect(not [i for i in service.items(wid) if i["status"] in ("pending", "unconfirmed")], "a payment is still pending after every window ended")
        _invariants(service, wid)
        _expect(verify_journal(os.path.join(base, "wallets", wid)).ok, "the journal hash chain does not verify")
        chain = load_chain(os.path.join(base, "wallets", wid, "receipts.jsonl"))
        _expect(verify_chain(chain, bytes.fromhex(service.public_key_hex())).ok, "the receipt chain does not verify")
        for item in service.items(wid):
            stats["captured"] += item["status"] in ("committed", "refunded")
            stats["cancelled"] += item["status"] == "cancelled"
            stats["refunded"] += item["status"] == "refunded"
            stats["expired"] += item["status"] == "expired"
        stats["unconfirmed_seen"] = sum(1 for r in service.journal_records(wid) if r["kind"] == "pay_unknown")
        return stats
    finally:
        service.close()


def payments_trial(kind: str, mode: str, index: int, seed: int) -> Trial:
    key = f"{seed}:{kind}:{mode}:{index}"
    base = tempfile.mkdtemp(prefix="scchaos")
    try:
        return Trial(key, "pass", "", _life(random.Random(f"second-chance-chaos:{seed}:{index}"), base))
    except _Violation as why:
        return Trial(key, "fail", str(why)[:300])
    except Exception as exc:
        return Trial(key, "fail", f"unexpected {type(exc).__name__}")
    finally:
        shutil.rmtree(base, ignore_errors=True)


def run(kind: str, mode: str, index: int, seed: int) -> Trial:
    if kind == "commit":
        r = run_fuzz_trial("commit", "any", index, seed)
        return Trial(f"{seed}:commit:any:{index}", r.status, r.message, dict(r.stats))
    return payments_trial(kind, mode, index, seed)

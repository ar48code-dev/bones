#!/usr/bin/env python3
"""Check the PayPal Sandbox provider of Staged Pay against the REAL PayPal sandbox. Run it yourself with your own sandbox credentials:

    export PAYPAL_CLIENT_ID=...        # from developer.paypal.com > Apps & Credentials > Sandbox
    export PAYPAL_CLIENT_SECRET=...
    python3 scripts/paypal_sandbox_check.py

It uses the same provider code as the app (`apps/second_chance/providers/paypal_sandbox.py`), and only the sandbox host (the provider refuses any other).
PayPal needs a buyer to approve each order, so the script prints a sandbox link twice: open it, log in with your sandbox PERSONAL (buyer) account, approve,
then come back; the script notices by itself. Amounts are $1.00 test money. Credentials are read from the environment and never printed.

Two paths are checked, each line printed as PASS or FAIL:
  1  authorize -> capture once (and again: still once) -> refund
  2  authorize -> void -> capture after the void is refused
Exit code: 0 all passed, 1 at least one check failed, 2 the check could not be made (credentials missing, PayPal not reachable)."""
from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable
from typing import Any, TextIO

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from apps.second_chance.providers.paypal_sandbox import ApprovalRequired, PayPalSandboxProvider        # noqa: E402
from apps.second_chance.providers.simulated import ProviderError                                        # noqa: E402
from bones.commit import CANCELLED, COMMITTED, FAILED, PENDING, REFUNDED                                # noqa: E402

S = 10**9
PAYLOAD = {"amount": 100, "currency": "USD", "payee": "Acme", "memo": "staged pay sandbox check", "window_ns": 120 * S}


def _authorize(provider: Any, key: str, out: TextIO, sleep: Callable[[float], None], patience: int) -> tuple[str, int] | None:
    """Stage; while PayPal asks for the buyer, show the link and poll until the approval (or give up)."""
    shown = False
    for _ in range(patience):
        try:
            return provider.stage(PAYLOAD, key)
        except ApprovalRequired as need:
            if not shown:
                print(f"  Open this link, log in as the sandbox BUYER and approve:\n  {need.url}", file=out)
                shown = True
            sleep(3)
    return None


def run(provider: Any, out: TextIO = sys.stdout, sleep: Callable[[float], None] = time.sleep, patience: int = 100) -> int:
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""), file=out)

    try:
        print("Path 1: authorize, capture once, refund", file=out)
        first = _authorize(provider, f"check-1-{int(time.time())}", out, sleep, patience)
        check("the buyer approval was seen and the order was authorized", first is not None)
        if first is not None:
            ref, _ = first
            check("status is pending while held", provider.status(ref) == PENDING, str(provider.status(ref)))
            check("capture succeeds", provider.commit(ref, 100) == COMMITTED)
            check("the same capture again changes nothing (still one capture)", provider.commit(ref, 100) == COMMITTED and provider.capture_count(ref) == 1,
                  f"captures: {provider.capture_count(ref)}")
            check("a capture of another amount is refused", provider.commit(ref, 50) == FAILED)
            check("PayPal says committed", provider.status(ref) == COMMITTED, str(provider.status(ref)))
            check("a void after capture is refused", provider.cancel(ref) == FAILED)
            check("refund succeeds", provider.refund(ref, 100) == REFUNDED)
            check("PayPal says refunded", provider.status(ref) == REFUNDED, str(provider.status(ref)))
        print("Path 2: authorize, void", file=out)
        second = _authorize(provider, f"check-2-{int(time.time())}", out, sleep, patience)
        check("the second order was approved and authorized", second is not None)
        if second is not None:
            ref2, _ = second
            check("void releases the hold", provider.cancel(ref2) == CANCELLED)
            check("void again changes nothing", provider.cancel(ref2) == CANCELLED)
            check("PayPal says cancelled", provider.status(ref2) == CANCELLED, str(provider.status(ref2)))
            check("a capture after the void is refused and nothing is captured", provider.commit(ref2, 100) == FAILED and provider.capture_count(ref2) == 0)
    except ProviderError as exc:
        print(f"The check could not be completed: {exc}", file=out)
        return 2
    failed = [name for name, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks passed" + (f"; FAILED: {', '.join(failed)}" if failed else "."), file=out)
    return 1 if failed else 0


def main() -> int:
    missing = [v for v in ("PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET") if not os.environ.get(v, "").strip()]
    if missing:
        print("Set these environment variables first (values are never printed): " + ", ".join(missing), file=sys.stderr)
        return 2
    provider = PayPalSandboxProvider(time.time_ns, os.environ["PAYPAL_CLIENT_ID"].strip(), os.environ["PAYPAL_CLIENT_SECRET"].strip())
    return run(provider)


if __name__ == "__main__":
    sys.exit(main())

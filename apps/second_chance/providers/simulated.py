"""SimulatedProvider: a SIMULATION of a payment provider's authorize / capture / void / refund flow. An in-memory ledger; no network, no credentials,
no money. It implements the provider port of `bones.commit` (stage, commit, cancel, refund, status) and adds `report`, `refs`, `capture_count` and
failure injection so the app can show what it does when a provider times out or errors.

States (the provider's own words): AUTHORIZED -> CAPTURED -> REFUNDED, or AUTHORIZED -> VOIDED, or AUTHORIZED -> EXPIRED when the authorization runs
out. `status()` maps them to the port's words: pending, committed, refunded, cancelled, expired.

Its rules are the ones a real provider has and the app must not rely on being kind: a capture is idempotent for the same amount and refused for any
other; no capture above what was authorized; no capture after void or expiry; no void after capture; a refund only after capture and never above it;
staging is idempotent by key. Injected failures: `timeout_before` (the call never reached the provider), `timeout_after` (it did its work but the
answer was lost), `error` (it refused to start), `duplicate` (the call arrived twice)."""
from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from bones.commit import CANCELLED, COMMITTED, EXPIRED, FAILED, PENDING, REFUNDED

OPS = ("stage", "commit", "cancel", "refund")
KINDS = ("timeout_before", "timeout_after", "error", "duplicate")
MAX_INJECT = 10


class ProviderError(Exception):
    """The provider answered with an error. The call did NOT take effect."""


class ProviderTimeout(ProviderError):
    """No answer came back. The call may or may not have taken effect: ask the provider's status before doing anything else."""


class SimulatedProvider:
    label = "Simulated provider"
    simulated = True

    def __init__(self, clock: Callable[[], int], grace_ns: int = 60 * 10**9) -> None:
        if type(grace_ns) is not int or grace_ns < 0:
            raise ValueError("grace_ns must be a whole number of nanoseconds, zero or more")
        self._clock, self._grace = clock, grace_ns
        self._lock = threading.RLock()
        self._recs: dict[str, dict[str, Any]] = {}
        self._by_key: dict[str, str] = {}
        self._inject: dict[str, list[str]] = {op: [] for op in OPS}
        self._next = 0
        self._calls = 0

    # --- failure injection -------------------------------------------------------------------------------------------
    def inject(self, op: str, kind: str, count: int = 1) -> None:
        if op not in OPS or kind not in KINDS or type(count) is not int or not 1 <= count <= MAX_INJECT:
            raise ValueError(f"inject(op in {OPS}, kind in {KINDS}, count 1 to {MAX_INJECT})")
        with self._lock:
            self._inject[op].extend([kind] * count)

    def pending_injections(self) -> int:
        with self._lock:
            return sum(len(v) for v in self._inject.values())

    def _run(self, op: str, effect: Callable[[], Any]) -> Any:
        with self._lock:
            self._calls += 1
            kind = self._inject[op].pop(0) if self._inject[op] else None
            if kind == "timeout_before":
                raise ProviderTimeout(f"{op}: the provider did not answer (the call never arrived)")
            if kind == "error":
                raise ProviderError(f"{op}: the provider returned an error")
            result = effect()
            if kind == "duplicate":
                effect()                                          # the same call delivered twice: idempotency must absorb it
            if kind == "timeout_after":
                raise ProviderTimeout(f"{op}: the provider did not answer (the call may have arrived)")
            return result

    # --- helpers -----------------------------------------------------------------------------------------------------
    def _state(self, rec: dict[str, Any]) -> str:
        if rec["state"] == "AUTHORIZED" and self._clock() >= rec["expires_at"]:
            rec["state"] = "EXPIRED"
        return rec["state"]

    @staticmethod
    def _ok_amount(value: Any) -> bool:
        return type(value) is int and value > 0

    # --- the port ----------------------------------------------------------------------------------------------------
    def stage(self, payload: dict[str, Any], idempotency_key: str) -> tuple[str, int]:
        if not isinstance(payload, dict) or not self._ok_amount(payload.get("amount")) or not self._ok_amount(payload.get("window_ns")):
            raise ValueError("a payment needs a positive whole 'amount' (minor units) and a positive 'window_ns'")
        if not isinstance(idempotency_key, str) or not idempotency_key:
            raise ValueError("an idempotency key is needed")

        def effect() -> tuple[str, int]:
            known = self._by_key.get(idempotency_key)
            if known is not None:
                return known, self._recs[known]["expires_at"]
            self._next += 1
            ref = f"SIM-{self._next:06d}"
            now = self._clock()
            self._recs[ref] = {"state": "AUTHORIZED", "authorized": payload["amount"], "captured": 0, "refunded": 0, "captures": 0, "key": idempotency_key,
                               "staged_at": now, "expires_at": now + payload["window_ns"] + self._grace}
            self._by_key[idempotency_key] = ref
            return ref, self._recs[ref]["expires_at"]
        return self._run("stage", effect)

    def commit(self, ref: str, amount: int) -> str:
        def effect() -> str:
            rec = self._recs.get(ref)
            if rec is None:
                return FAILED
            state = self._state(rec)
            if state == "CAPTURED":
                return COMMITTED if amount == rec["captured"] else FAILED     # the same capture again changes nothing; another amount is refused
            if state != "AUTHORIZED" or not self._ok_amount(amount) or amount > rec["authorized"]:
                return FAILED
            rec["state"], rec["captured"] = "CAPTURED", amount
            rec["captures"] += 1
            return COMMITTED
        return self._run("commit", effect)

    def cancel(self, ref: str) -> str:
        def effect() -> str:
            rec = self._recs.get(ref)
            if rec is None:
                return FAILED
            state = self._state(rec)
            if state == "AUTHORIZED":
                rec["state"] = "VOIDED"
                return CANCELLED
            return CANCELLED if state in ("VOIDED", "EXPIRED") else FAILED     # a hold that is already released stays released; after capture there is nothing to void
        return self._run("cancel", effect)

    def refund(self, ref: str, amount: int) -> str:
        def effect() -> str:
            rec = self._recs.get(ref)
            if rec is None:
                return FAILED
            state = self._state(rec)
            if state == "REFUNDED":
                return REFUNDED if amount == rec["refunded"] else FAILED         # the same refund again changes nothing; another amount is refused
            if state != "CAPTURED" or not self._ok_amount(amount) or amount > rec["captured"]:
                return FAILED
            rec["state"], rec["refunded"] = "REFUNDED", amount
            return REFUNDED
        return self._run("refund", effect)

    def status(self, ref: str) -> str | None:
        """Reading is never subject to injected failures: it is what reconciliation relies on."""
        with self._lock:
            rec = self._recs.get(ref)
            if rec is None:
                return None
            return {"AUTHORIZED": PENDING, "CAPTURED": COMMITTED, "VOIDED": CANCELLED, "EXPIRED": EXPIRED, "REFUNDED": REFUNDED}[self._state(rec)]

    # --- what the app and the tests read -----------------------------------------------------------------------------
    def report(self, ref: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._recs.get(ref)
            if rec is None:
                return None
            return {"state": self._state(rec), "authorized": rec["authorized"], "captured": rec["captured"], "refunded": rec["refunded"],
                    "expires_at": rec["expires_at"], "staged_at": rec["staged_at"], "key": rec["key"]}

    def call_count(self) -> int:
        """How many times the app called the provider (reads of status or report are not calls)."""
        with self._lock:
            return self._calls

    def refs(self) -> list[str]:
        with self._lock:
            return list(self._recs)

    def capture_count(self, ref: str) -> int:
        with self._lock:
            return self._recs[ref]["captures"]

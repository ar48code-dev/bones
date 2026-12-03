"""Staged commits with a cancel window (R15, R16, R21).

A staged commit is the control for actions that have a cancel window (a payment: authorize now, capture later, void to
cancel). This module is a pure state machine over an injected provider port and an injected clock; the engine journals
the transitions. Times are integer nanoseconds, like the engine's clock.

States: PENDING -> COMMITTED | CANCELLED | EXPIRED | FAILED. All four are final for the stage; a COMMITTED payment can
later become REFUNDED (a new, separate compensating step: a refund is never called "undo").

Standard library only. No module-level state."""
from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Protocol, Tuple

PENDING = "pending"
COMMITTED = "committed"
CANCELLED = "cancelled"
EXPIRED = "expired"
FAILED = "failed"
REFUNDED = "refunded"


class Provider(Protocol):
    """The provider port. SimulatedProvider (apps) and an optional sandbox provider implement it."""

    def stage(self, payload: Dict[str, Any], idempotency_key: str) -> Tuple[str, int]: ...
    def commit(self, ref: str, amount: int) -> str: ...
    def cancel(self, ref: str) -> str: ...
    def refund(self, ref: str, amount: int) -> str: ...
    def status(self, ref: str) -> Optional[str]: ...


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


@dataclass(frozen=True)
class StagedView:
    """A read-only copy of one staged commit, for the timeline (R20). Changing it changes nothing in the state machine."""
    ref: str
    payload: Dict[str, Any]
    status: str
    staged_at: int
    expires_at: int
    amount: Optional[int]
    captured_at: Optional[int]


class _Record:
    __slots__ = ("ref", "payload", "key", "staged_at", "expires_at", "status", "amount", "captured_at")

    def __init__(self, ref: str, payload: Dict[str, Any], key: str, staged_at: int, expires_at: int) -> None:
        self.ref, self.payload, self.key, self.staged_at, self.expires_at = ref, payload, key, staged_at, expires_at
        self.status: str = PENDING
        self.amount: Optional[int] = None
        self.captured_at: Optional[int] = None


class StagedCommit:
    def __init__(self, provider: Provider, clock: Callable[[], int]) -> None:
        self._provider = provider
        self._clock = clock
        self._records: Dict[str, _Record] = {}
        self._by_key: Dict[str, str] = {}

    # --- staging -----------------------------------------------------------------------------------------------
    def stage(self, payload: Dict[str, Any], idempotency_key: str) -> Tuple[str, int]:
        """Stage a payment. The same key replays the same ref (and refuses a different payload)."""
        amount = payload.get("amount") if isinstance(payload, dict) else None
        if not _is_positive_int(amount):
            raise ValueError("a staged commit needs a positive integer 'amount' (minor units)")
        known = self._by_key.get(idempotency_key)
        if known is not None:
            rec = self._records[known]
            if rec.payload != payload:
                raise ValueError("idempotency key already used with a different payload")
            return rec.ref, rec.expires_at
        ref, expires_at = self._provider.stage(dict(payload), idempotency_key)
        self._records[ref] = _Record(ref, dict(payload), idempotency_key, self._clock(), expires_at)
        self._by_key[idempotency_key] = ref
        return ref, expires_at

    # --- transitions -------------------------------------------------------------------------------------------
    def commit(self, ref: str, amount: int) -> str:
        """Capture. Returns COMMITTED, or FAILED with the state unchanged (wrong amount, not pending) or EXPIRED-and-failed."""
        rec = self._records.get(ref)
        if rec is None:
            return FAILED
        if rec.status == COMMITTED:
            return COMMITTED                               # idempotent: the first amount stays
        if rec.status != PENDING:
            return FAILED
        if self._clock() >= rec.expires_at:                # the window is over at the deadline itself
            self.check_expiry(ref)
            return FAILED
        if not _is_positive_int(amount) or amount > rec.payload["amount"]:
            return FAILED                                  # refused before it reaches the provider; stays PENDING
        if self._provider.commit(ref, amount) != COMMITTED:
            rec.status = FAILED
            return FAILED
        rec.status, rec.amount, rec.captured_at = COMMITTED, amount, self._clock()
        return COMMITTED

    def cancel(self, ref: str) -> str:
        rec = self._records.get(ref)
        if rec is None:
            return FAILED
        if rec.status == CANCELLED:
            return CANCELLED                               # idempotent
        if rec.status != PENDING:
            return FAILED
        if self._provider.cancel(ref) != CANCELLED:
            rec.status = FAILED
            return FAILED
        rec.status = CANCELLED
        return CANCELLED

    def check_expiry(self, ref: str) -> Optional[str]:
        """At or after the deadline, release the hold at the provider and record EXPIRED. None when nothing happened."""
        rec = self._records.get(ref)
        if rec is None or rec.status != PENDING or self._clock() < rec.expires_at:
            return None
        if self._provider.cancel(ref) != CANCELLED:
            rec.status = FAILED
            return FAILED
        rec.status = EXPIRED
        return EXPIRED

    def refund(self, ref: str, amount: int) -> str:
        """A compensating step after capture. It is not an undo and it never exceeds what was captured."""
        rec = self._records.get(ref)
        if rec is None or rec.status != COMMITTED or rec.amount is None:
            return FAILED
        if not _is_positive_int(amount) or amount > rec.amount:
            return FAILED
        if self._provider.refund(ref, amount) != REFUNDED:
            return FAILED
        rec.status = REFUNDED
        return REFUNDED

    # --- queries -----------------------------------------------------------------------------------------------
    def status(self, ref: str) -> Optional[str]:
        rec = self._records.get(ref)
        return rec.status if rec else None

    def amount(self, ref: str) -> Optional[int]:
        rec = self._records.get(ref)
        return rec.amount if rec and rec.status in (COMMITTED, REFUNDED) else None

    def views(self) -> Tuple[StagedView, ...]:
        """Every staged commit, in the order they were staged, as read-only copies."""
        return tuple(StagedView(r.ref, copy.deepcopy(r.payload), r.status, r.staged_at, r.expires_at, r.amount, r.captured_at)
                     for r in self._records.values())

"""Staged commits with a cancel window (R15, R16).

A staged commit is the control for actions that have a cancel window. The state machine lives here and is pure;
the engine journals the transitions. The provider port is injectable (SimulatedProvider for the apps, PayPal for
an optional real provider). All states are final: PENDING -> COMMITTED | CANCELLED | EXPIRED | FAILED.

Standard library only. No hidden state."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

# State constants (R15)
PENDING = "pending"
COMMITTED = "committed"
CANCELLED = "cancelled"
EXPIRED = "expired"
FAILED = "failed"
REFUNDED = "refunded"


class Provider(Protocol):
    """The provider port: injected implementation for staged commits.
    
    A provider wraps an external payment system (SimulatedProvider, PayPal). It is not part of the BONES
    skeleton - it lives in the apps.
    """

    def stage(self, payload: dict[str, Any], idempotency_key: str) -> tuple[str, float]:
        """Create a staged payment. Returns (provider_ref, expires_at)."""
        ...

    def commit(self, ref: str, amount: int) -> str:
        """Capture the payment. Returns the new status."""
        ...

    def cancel(self, ref: str) -> str:
        """Cancel the payment. Returns the new status."""
        ...

    def refund(self, ref: str, amount: int) -> str:
        """Refund a captured payment. Returns the new status."""
        ...

    def status(self, ref: str) -> str | None:
        """Query the payment status. Returns the status string or None if unknown."""
        ...


@dataclass(frozen=True)
class StagedRecord:
    """One staged commit, stored in memory (the engine journals the transitions)."""
    ref: str
    payload: dict[str, Any]
    idempotency_key: str
    staged_at: float
    expires_at: float
    status: str = PENDING
    amount: int | None = None
    captured_at: float | None = None
    failed_reason: str | None = None


class StagedCommit:
    """Pure state machine for staged commits. Injectable clock and provider port.

    The engine calls stage(), then at the deadline checks check_expiry() or later calls commit()/cancel().
    All state transitions are journaled by the engine; this class only manages the in-memory state.
    """

    def __init__(self, provider: Provider, clock: Callable[[], float] | None = None) -> None:
        self._provider = provider
        self._clock = clock or (lambda: __import__("time").time())
        self._staged: dict[str, StagedRecord] = {}          # ref -> record
        self._idempotency: dict[str, str] = {}              # idempotency_key -> ref

    def stage(self, payload: dict[str, Any], idempotency_key: str) -> tuple[str, float]:
        """Stage a new payment. Returns (ref, expires_at)."""
        # Idempotency: same key returns the same ref
        if idempotency_key in self._idempotency:
            ref = self._idempotency[idempotency_key]
            record = self._staged[ref]
            return ref, record.expires_at

        # Call the provider
        ref, expires_at = self._provider.stage(payload, idempotency_key)

        # Store the record
        record = StagedRecord(
            ref=ref,
            payload=payload,
            idempotency_key=idempotency_key,
            staged_at=self._clock(),
            expires_at=expires_at,
        )
        self._staged[ref] = record
        self._idempotency[idempotency_key] = ref
        return ref, expires_at

    def commit(self, ref: str, amount: int) -> str:
        """Commit a staged payment. Returns the new status. Enforces P10 (idempotent) and P11 (captured <= staged)."""
        record = self._staged.get(ref)
        if not record:
            # Unknown ref - call provider anyway for real integration
            return self._provider.commit(ref, amount)

        if record.status == COMMITTED:
            return COMMITTED  # P10: idempotent - never change the captured amount

        if record.status != PENDING:
            return FAILED

        # P11: verify amount doesn't exceed staged amount
        staged_amount = record.payload.get("amount")
        if staged_amount is not None and amount > staged_amount:
            amount = staged_amount  # Cap at staged amount

        # Call the provider
        result = self._provider.commit(ref, amount)
        if result == COMMITTED:
            # Update our record
            self._staged[ref] = StagedRecord(
                ref=record.ref,
                payload=record.payload,
                idempotency_key=record.idempotency_key,
                staged_at=record.staged_at,
                expires_at=record.expires_at,
                status=COMMITTED,
                amount=amount,
                captured_at=self._clock(),
            )
        return result

    def cancel(self, ref: str) -> str:
        """Cancel a staged payment. Returns the new status (idempotent)."""
        record = self._staged.get(ref)
        if not record:
            result = self._provider.cancel(ref)
            return result if result else CANCELLED

        if record.status == CANCELLED:
            return CANCELLED  # Idempotent
        if record.status != PENDING:
            return FAILED

        result = self._provider.cancel(ref)
        if result == CANCELLED:
            self._staged[ref] = StagedRecord(
                ref=record.ref,
                payload=record.payload,
                idempotency_key=record.idempotency_key,
                staged_at=record.staged_at,
                expires_at=record.expires_at,
                status=CANCELLED,
            )
        return result

    def refund(self, ref: str, amount: int) -> str:
        """Refund a captured payment. Returns the new status."""
        record = self._staged.get(ref)
        if not record:
            return self._provider.refund(ref, amount)

        if record.status != COMMITTED:
            return FAILED

        result = self._provider.refund(ref, amount)
        if result == REFUNDED:
            self._staged[ref] = StagedRecord(
                ref=record.ref,
                payload=record.payload,
                idempotency_key=record.idempotency_key,
                staged_at=record.staged_at,
                expires_at=record.expires_at,
                status=REFUNDED,
                amount=record.amount,
                captured_at=record.captured_at,
            )
        return result

    def status(self, ref: str) -> str | None:
        """Query the status of a staged payment."""
        record = self._staged.get(ref)
        if record:
            return record.status
        # Fall back to provider
        return self._provider.status(ref)

    def check_expiry(self, ref: str) -> str | None:
        """Check if a staged payment has expired. Returns the new status or None if still pending."""
        record = self._staged.get(ref)
        if not record or record.status != PENDING:
            return None

        if self._clock() >= record.expires_at:
            # Expired - just mark as expired in our state, no need to call provider (it already expired by time)
            self._staged[ref] = StagedRecord(
                ref=record.ref,
                payload=record.payload,
                idempotency_key=record.idempotency_key,
                staged_at=record.staged_at,
                expires_at=record.expires_at,
                status=EXPIRED,
            )
            return EXPIRED
        return None

    def amount(self, ref: str) -> int | None:
        """Get the captured amount, if committed."""
        record = self._staged.get(ref)
        return record.amount if record and record.status == COMMITTED else None
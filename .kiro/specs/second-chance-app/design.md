> **CUT on 2026-11-30 (owner decision).** Second Chance is not built and not claimed. This file is kept as design history. See `docs/PLAN.md`.

# Design: Second Chance

## Layout
`apps/second_chance/server.py` (FastAPI), `static/`, `providers/simulated.py`, `providers/paypal_sandbox.py`, `planner.py` (payment intent parser: rule-based; optional model behind the Planner interface), `README.md`.

## Provider port (from bones.commit)
`stage(payload, key) -> ref` (`key` is the idempotency key), `commit(ref, amount) -> status`, `cancel(ref) -> status`, `refund(ref, amount) -> status`, `status(ref) -> status`. Identical to the port in `bones-runtime/design.md`.
SimulatedProvider: in-memory ledger; states AUTHORIZED, CAPTURED, VOIDED, EXPIRED, REFUNDED; configurable windows; failure injection (timeout, error, duplicate delivery); idempotent by key.
PayPalSandboxProvider (CUT for v1, kept as a design note): Orders v2 `intent=AUTHORIZE`; capture and void through the Payments API on the authorization id; sandbox base URL only; credentials from `PAYPAL_CLIENT_ID` and `PAYPAL_CLIENT_SECRET` environment variables; requires a sandbox buyer approval step, so it is demo-only and off by default. Verify endpoints in PayPal's current documentation before coding.

## API
`POST /api/session`; `POST /api/policy` (create, signed); `POST /api/plan` `{intent, planner}`; `POST /api/plan/{id}/approve`; `POST /api/commit/{id}/cancel`; `POST /api/commit/{id}/capture-now`; `POST /api/commit/{id}/refund`; `GET /api/timeline`; `GET /api/receipt/{id}`; `POST /api/chaos` (inject provider failure); `GET /health`.

## State machine (R15)
PENDING -> COMMITTED | CANCELLED | EXPIRED | FAILED (final). COMMITTED -> REFUNDED is a separate compensating record, not a reversal of the state machine.

## UI
Payment intent box, plan card (payee, amount, hold window, class badge), policy panel, timeline with countdown rings and Cancel, receipts, clear "Refund (not undo)" wording, simulated badge.

## Testing
Property P10 and P11 plus: idempotency (same key, same result); parity of ledger and provider after random sequences of approve, cancel, timeout, duplicate; policy limit never exceeded across random plans; evil planner never gets past the policy.

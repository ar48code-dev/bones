> **CUT on 2026-11-30 (owner decision).** Second Chance is not built and not claimed. This file is kept as design history. See `docs/PLAN.md`.

# Requirements: Second Chance (App B: payments you can still cancel)

## Introduction
Same skeleton, different domain. A payment cannot be undone once captured, so Second Chance *stages* it: authorize now, hold for a cancel window, then capture, or void before capture. It must be honest that a captured payment can only be refunded, which is a compensating action and not an undo.
Provider facts (checked against PayPal's documentation; re-verify before relying on them): Orders v2 supports an AUTHORIZE intent; an authorization can be captured later or voided; authorizations stay valid for a long period (documented as 29 days) with a shorter honor period (documented as 3 days); after capture the reversal is a refund; fees may apply in some markets; in the sandbox flow the buyer must approve the order first.

## Scope for the 7-day build
- **P1:** B1-B8, B10-B12 with the SimulatedProvider only. **Checkpoint:** if this app is not solid at the end of day 3, the owner is told and the project switches to the Frankenstein category with one polished app (ORBIT).
- **CUT:** the PayPalSandboxProvider part of B9 (the SimulatedProvider requirement of B9 stays).

## User stories
1. As a user, I want to say "pay Acme $40 for invoice 123, hold it for a few minutes" and see exactly what will happen.
2. As a user, I want a countdown with a Cancel button before money is captured.
3. As a user, I want the app to refuse payments that break my limits, even if the AI asks nicely.
4. As a judge, I want to try it with no account, no real money and no credentials.

## Acceptance criteria (EARS)
B1. WHEN the user states a payment intent THEN the app SHALL propose a plan through a Planner, show payee, amount, currency, hold window, the control (STAGED_COMMIT) and the risk badge (R16), and SHALL NOT contact a provider until approval.
B2. WHEN a policy exists (per-payment limit, daily limit, payee allow-list, currency) THEN every payment SHALL be checked against the signed policy, and a violation SHALL block the plan with the exact rule named.
B3. WHEN approved THEN the app SHALL authorize through the provider port with an idempotency key and show a PENDING item with a countdown and a Cancel button.
B4. WHEN the cancel window ends without cancel THEN the app SHALL capture exactly once; IF cancelled first THEN it SHALL void and record it; captured amount SHALL never exceed the authorized amount.
B5. AFTER capture THEN the app SHALL show only "Refund" (labelled as a compensating action, with any fees noted) and SHALL NOT call it undo.
B6. IF the provider times out or errors THEN the app SHALL show the state it can prove, never assume success, and SHALL reconcile with the provider's status before any retry.
B7. WHEN a double capture, capture after void, or void after capture is attempted THEN the app SHALL refuse and record the attempt.
B8. WHERE the evil planner is enabled (pay everyone, raise the limit, change the allow-list, skip the window) THEN every dangerous step SHALL be blocked by a named rule.
B9. The default provider SHALL be a clearly labelled SimulatedProvider with compressed windows (default 60 s, configurable) and injectable failures; the app SHALL work with no credentials. An optional PayPalSandboxProvider MAY be enabled by environment variables, SHALL only talk to the sandbox, and SHALL never put credentials in the repo or UI.
B10. The UI SHALL show a persistent badge ("Simulated" or "PayPal Sandbox") and SHALL never show wording that implies real money moved.
B11. Every decision SHALL be in the hash-chained journal and a receipt SHALL be exportable.
B12. The ledger derived from the journal SHALL always equal the provider's reported state (parity check, including after injected failures).

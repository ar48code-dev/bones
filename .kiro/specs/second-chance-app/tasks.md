> **CUT on 2026-11-30 (owner decision).** Second Chance is not built and not claimed. This file is kept as design history. See `docs/PLAN.md`.

# Tasks: Second Chance (needs bones-runtime T10, T11, T11a, T12, T14)
Priority: all [P1] except the cut item. Checkpoint at the end of day 3: if not solid, tell the owner and switch to Frankenstein with one polished app.

- [ ] B-1 [P1] SimulatedProvider with windows, failure injection and idempotency; port `stage(payload, key)`, `commit(ref, amount)`, `cancel(ref)`, `refund(ref, amount)`, `status(ref)`. (B4, B6, B9)
- [ ] B-2 [P1] Payment intent planner (rules) + Ed25519-signed policy limits. (B1, B2)
- [ ] B-3 [P1] Staged flow: approve -> authorize -> countdown -> capture or void; single-capture guarantee. (B3, B4, B7)
- [ ] B-4 [P1] Refund as a labelled compensating action; badge goes PARTIALLY_REVERSIBLE -> NO_UNDO after capture (R16). (B5)
- [ ] B-5 [P1] Failure handling and reconciliation with provider status. (B6, B12)
- [ ] B-6 [P1] Evil planner and named-rule rejections. (B8)
- [ ] B-7 [P1] Front end with badge, countdown, timeline, honest wording. (B10)
- [ ] B-8 [P1] Journal, receipts, parity check. (B11, B12)
- [ ] B-10 [P1] README for this app, Dockerfile, deploy, update docs/REAL_VS_SIMULATED.md.
- [ ] B-9 [CUT] Optional PayPalSandboxProvider behind env flags.

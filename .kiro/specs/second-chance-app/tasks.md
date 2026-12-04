# Tasks: Second Chance (needs bones-runtime T10, T11, T11a, T12, T14)
Priority: all [P1] except the cut item. **Quality gate:** Second Chance is done when the simulated provider works end to end, its property tests pass, and the app runs with one command. If it cannot meet that, tell the owner and propose options; nothing is cut or reordered on its own.

- [x] B-1 [P1] SimulatedProvider with windows, failure injection and idempotency; port `stage(payload, key)`, `commit(ref, amount)`, `cancel(ref)`, `refund(ref, amount)`, `status(ref)`. (B4, B6, B9)
- [x] B-2 [P1] Payment intent planner (rules) + Ed25519-signed policy limits. (B1, B2)
- [x] B-3 [P1] Staged flow: approve -> authorize -> countdown -> capture or void; single-capture guarantee. (B3, B4, B7)
- [x] B-4 [P1] Refund as a labelled compensating action; badge goes PARTIALLY_REVERSIBLE -> NO_UNDO after capture (R16). (B5)
- [x] B-5 [P1] Failure handling and reconciliation with provider status. (B6, B12)
- [x] B-6 [P1] Evil planner and named-rule rejections. (B8)
- [x] B-7 [P1] Front end with badge, countdown, timeline, honest wording. (B10)
- [x] B-8 [P1] Journal, receipts, parity check. (B11, B12)
- [ ] B-10 [P1] (README, Dockerfile, image build and run, docs rows done; not deployed because the host is not chosen, so left open) README for this app, Dockerfile, deploy, update docs/REAL_VS_SIMULATED.md.
- [ ] B-9 [P1] (adapter, sandbox-only guard, service and page wiring, `scripts/paypal_sandbox_check.py` and tests against a stand-in are done; left open until the check has been run against the real PayPal sandbox with real credentials) Optional PayPalSandboxProvider behind env flags.

# Requirements: Proof and playground ("break it yourself")

## Introduction
Judges should be able to attack the runtime and see real results. This spec covers the randomized proof harness, the chaos panel in both apps, and the public scorecard page.

## Acceptance criteria (EARS)
P-1. WHEN `python -m bones.fuzz --trials N --seed S` runs THEN it SHALL execute N random trees and plans on the real engine and print a JSON scorecard: E1/E2/E3 restore counts, crash-recovery results, external-edit conflict detection, scope-escape blocks, simulator parity, staged-commit invariants, with the command and seed recorded.
P-2. WHEN a user presses "Chaos" in a hosted session THEN the app SHALL run a bounded randomized proof (default 100 trials, time capped) in temporary folders and show live counters and any failure with its seed so it can be replayed.
P-3. WHEN a user submits their own plan JSON THEN the app SHALL validate and run it in the sandbox only, and show the exact rejection rule for anything refused (scope, schema, class).
P-4. WHEN chaos injects a crash THEN the app SHALL show recovery and verified undo; WHEN it injects an external edit THEN it SHALL show the conflict and the preserved edit.
P-5. The scorecard page SHALL show results from real runs only, with the date, command, seed and commit hash, and SHALL list what is outside the guarantee (CONTRACT section 10) next to the numbers.
P-6. Any trial failure SHALL be shown, never hidden or retried silently.
P-7. Caps: trials, files, bytes, seconds per request; rate limiting; cleanup of temp folders; no host files touched.
P-8. The scorecard SHALL include the mutation-testing result (killed/total, list of surviving mutants, command; bones-runtime R25), the crash-model result labelled "against our disk model, not real hardware" (R24), and the scope mode and rename mode of the host that produced it (R22).

## Scope for the 7-day build
- **P0:** P-1, P-2, P-4, P-5 (scorecard page from real runs), P-6, P-7, P-8.
- **P1:** P-3 (attack panel with a plan JSON box and named-rule rejections).

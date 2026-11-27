# Requirements: BONES runtime (the skeleton)

## Introduction
A reusable, model-agnostic runtime that lets an AI agent *propose* actions while code *decides*, *records* and *reverses* them. Source of truth for equivalence levels E1-E3 and the guarantees: `docs/CONTRACT.md`. Seed code with tested behavior: `_reference/` (disclosed pre-existing work).

## User stories
1. As an app developer, I want a closed, typed action vocabulary so that a model cannot make my app do anything outside it.
2. As an end user, I want to see exactly what will change before anything changes.
3. As an end user, I want to undo, and to be told honestly whether the undo fully worked.
4. As an app developer, I want one timeline that covers undoable, cancellable and blocked actions.
5. As a reviewer, I want signed policies and a tamper-evident record of every decision.

## Acceptance criteria (EARS)
R1. WHEN a plan is submitted THEN the runtime SHALL reject any action outside the closed schema, unknown fields, or an empty or oversized plan, before reading or changing state.
R2. WHEN any path resolves (including through symlinks) outside the approved scope roots, or into a protected path THEN the runtime SHALL reject the whole plan and change nothing.
R3. WHEN a plan is previewed THEN the runtime SHALL predict the resulting state with a dry-run simulator that never touches the disk, AND for every executed plan the real state at E2 SHALL equal the prediction, with identical accept/reject decisions at every step.
R4. IF a precondition fails during execution THEN the runtime SHALL undo the steps already executed in that plan, return to E3, and report the failing step (atomic plans).
R5. WHEN an action is about to change state THEN the runtime SHALL durably record intent and all reversal information (old mode, vault location, hashes, modification times of affected folders) before changing anything.
R6. IF the process stops during a plan THEN on restart the runtime SHALL decide whether the last step took effect, clean orphaned vault copies, make the journal consistent, and refuse new plans until that is done.
R7. WHEN undo is requested AND the current state matches what the plan left THEN the runtime SHALL restore E3 and verify it by re-reading the state.
R8. IF an object changed after the plan (hash mismatch, path occupied, folder not empty) THEN the runtime SHALL refuse to undo that step, preserve the change, and report the conflict.
R9. WHEN undo finishes THEN the runtime SHALL report per-step results and SHALL NOT report full restoration unless verification passed.
R10. The runtime SHALL NOT represent or execute free-form shell commands, permanent deletion, or unknown network writes.
R11. WHEN a plan has more than N actions THEN the plan summary SHALL group counts by action type, risk class and top-level folder, and execution SHALL require an additional confirmation above M actions.
R12. IF the vault lacks capacity for the bytes a plan would move into it THEN the runtime SHALL reject the plan before execution.
R13. Journal entries SHALL be hash-chained and persisted with fsync; `verify_journal` SHALL detect any modified, removed or reordered entry.
R14. WHEN undo is requested twice THEN the second request SHALL change nothing and say so.
R15. WHEN an action of class STAGED_COMMIT is approved THEN the runtime SHALL stage it with a cancel window; WHEN the window ends without a cancel THEN it SHALL commit exactly once (idempotent); WHEN cancelled before commit THEN it SHALL void and record it; states PENDING -> COMMITTED | CANCELLED | EXPIRED | FAILED SHALL be final.
R16. Every action type SHALL declare, on two separate axes: (1) exactly one control, the primary field (JOURNAL_UNDO, STAGED_COMMIT or HARD_GATE), and (2) one risk badge shown in the UI (FULLY_REVERSIBLE, PARTIALLY_REVERSIBLE or NO_UNDO). A HARD_GATE action is not expressible: any plan containing one SHALL be rejected. A plan's risk badge SHALL be the worst badge among its actions and SHALL be shown to the user, together with each action's control. A STAGED_COMMIT item's badge is PARTIALLY_REVERSIBLE while it is pending (it can be cancelled) and NO_UNDO after commit (only a compensating refund exists).
R17. WHEN a policy (scope roots, protected paths, limits, payee allow-list) is loaded THEN the runtime SHALL verify its Ed25519 signature against a pinned public key and refuse to run with an unsigned or modified policy. Ed25519 (one implementation, `bones/ed25519.py`, pure Python per RFC 8032, checked against the RFC test vectors) SHALL be the only signature scheme, used for policies and receipts; HMAC-SHA256 SHALL be used only for short-lived approval tokens. Private keys SHALL live in a file with mode 0600 outside the repository. Signatures are tamper-evident, not tamper-proof against the machine's own user.
R18. The runtime SHALL accept plans only through a Planner interface; it SHALL enforce R1-R17 identically for every planner, including a deliberately malicious one.
R19. WHEN text is prepared for any model THEN the runtime SHALL mask secrets and personal data (emails, phone numbers, Luhn-valid card numbers, IP addresses, API-key patterns) and SHALL pass file contents only with explicit consent.
R20. The runtime SHALL expose one chronological timeline mixing executed, undone, pending (with countdown), cancelled, blocked and failed items, each with its control, its current risk badge (R16) and a per-item action (Undo, Cancel, none).
R21. Time and identifiers SHALL be injectable so that every time-dependent behavior is deterministic in tests.

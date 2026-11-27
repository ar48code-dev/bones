# Design: BONES runtime

## Modules (`bones/`)
```
actions.py     typed actions + JSON schema + control and risk badge     (R1, R10, R16)
scope.py       scope roots, protected paths, realpath/symlink checks    (R2)
fsstate.py     snapshots at E1/E2/E3, tree signatures                   (R3, R7)
simulate.py    dry-run simulator on snapshots (umask injectable)        (R3)
journal.py     JSONL write-ahead journal, fsync, hash chain, verify     (R5, R13)
vault.py       our own trash: content kept by id, capacity, retention   (R12)
engine.py      validate -> simulate -> apply -> record; undo; recover   (R4-R9, R14)
summary.py     large-plan grouping + confirmation thresholds            (R11)
commit.py      StagedCommit state machine + cancel window + provider port (R15)
ed25519.py     pure-Python RFC 8032 Ed25519 (sign/verify), the only signature scheme (R17)
policy.py      Ed25519-signed policy, load/verify                       (R17)
planners.py    Planner interface, RuleBasedOrganizer, EvilPlanner       (R18)
masking.py     secret/PII masking                                       (R19)
timeline.py    unified timeline view model                              (R20)
clock.py/ids.py injectable time and ids                                 (R21)
fuzz.py        randomized proof harness -> JSON scorecard               (proof)
```

## Data model (JSON shapes)
- Action: `{op, ...params}` with `op in {move, mkdir, trash, copy, chmod}` for JOURNAL_UNDO; `op in {authorize_payment}` etc. for STAGED_COMMIT (defined by apps through a registry the skeleton validates). Unknown `op` -> Rejected.
- Plan: `{plan_id, intent, planner, actions[], created_at}`. Two axes per action (R16): `control` (JOURNAL_UNDO | STAGED_COMMIT | HARD_GATE, primary field, drives behavior) and `risk_badge` (FULLY_REVERSIBLE | PARTIALLY_REVERSIBLE | NO_UNDO, display only). Plan risk badge = worst action badge.
- JournalEntry: `{seq, plan_id, action, touched_dirs{path: mtime_ns}, pre_sig, post_sig, old_mode?, vault_id?, status: intent|done|undone, prev_hash, hash}`.
- StagedCommit: `{commit_id, plan_id, kind, payload, state, window_ends_at, provider_ref?, idempotency_key, history[]}`.
- Receipt: `{plan_id, intent, steps[{action, before_hash, after_hash, result}], started, finished, prev_receipt_hash, hash, sig}` where `sig` is an Ed25519 signature over `hash`.
- Policy: `{version, scope_roots[], protected_paths[], limits{}, allowlists{}, created_at, sig}` with an Ed25519 `sig`. The private key is a file with mode 0600 outside the repo; the public key is pinned separately from the policy file (environment variable or user config directory), never stored beside it. Tamper-evident, not tamper-proof against the machine's own user (say so in docs).
- Approval tokens (not policies or receipts) use HMAC-SHA256 with a per-process secret, short expiry, single use.

## Algorithms
- apply(action): check -> write intent (inverse info first) -> fsync -> perform -> record post_sig -> mark done -> fsync.
- undo(plan): reverse journal order; before each inverse verify the object still matches post_sig; restore recorded folder mtimes; mark undone; re-snapshot and compare to the pre-plan snapshot at E3; return per-step results.
- recover(): inspect the last non-done entry: if the effect is present, finalize; else discard; remove orphan vault copies; then allow plans again.
- StagedCommit: PENDING --(window ends, not cancelled)--> COMMITTED; PENDING --cancel--> CANCELLED; PENDING --(authorization expired)--> EXPIRED; commit error -> FAILED (no silent retry beyond a configured count, each attempt journaled). Provider port (same in `second-chance-app/design.md`): `stage(payload, key) -> ref`, `commit(ref, amount)`, `cancel(ref)`, `refund(ref, amount)`, `status(ref)`. `refund` is a compensating action recorded separately; it is never an undo.
- Concurrency: one writer per scope root (lock file); readers never block.

## Errors
`Rejected(reason)` (nothing changed), `Conflict(step, reason)` (undo refused, user data preserved), `Crash` (test injection), `PolicyInvalid`. Never swallow errors; every error appears in the timeline.

## Testing strategy (Hypothesis; owned by requirements)
Generators: random trees (files, folders, symlinks, modes, mtimes), random valid and invalid plans, random crash points, random external edits, random clocks.
Properties: P1 undo restores E3 (R7); P2 simulator/executor parity (R3); P3 scope escape never mutates (R2); P4 failed plan rolls back (R4); P5 crash at any point then recover then undo restores E3 (R5, R6); P6 external edit is preserved and reported (R8); P7 second undo is a no-op (R14); P8 journal tamper is detected (R13); P9 schema rejects every op not in the set (R1, R10); P10 staged commit commits at most once and never after cancel (R15); P11 captured amount never exceeds the staged amount (apps); P12 unsigned or modified policy is refused (R17); P13 masking never leaves a Luhn-valid card number or an email (R19); P14 EvilPlanner plans never breach R1-R17 (R18).
Seed evidence to reproduce first (from `_reference/`): without restoring folder mtimes only 10 of 400 undos matched at E3; recovery failed for a no-op chmod until inverse info was written before the change.

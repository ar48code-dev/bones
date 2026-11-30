# Tasks: BONES runtime (do in order; run `make test` after each; commit after each; log findings in docs/BUILD_LOG.md)
Priority tags: [P0] must work perfectly, [P1] next, [P2] only if solid. Cut items are listed at the bottom. Status 2026-11-30: T0, T1, T2 and T17 are done (see `docs/BUILD_LOG.md`); the order of the rest is in `docs/PLAN.md`. Python floor 3.10.
Environment note: Hypothesis, jsonschema, FastAPI etc. must be installable (`pip install -r requirements.txt`). Property tests are never replaced by ad-hoc tests; if the environment cannot install them, work moves to an environment that can.

## P0
- [x] T0 [P0] (done 2026-11-30: `bones/errors.py`, Hypothesis profiles) Build the runtime FROM SCRATCH in this workspace from the requirements and design. `_reference/` is design reference only: read it to understand the contract and findings, never copy code from it. Done so far: `tests/unit/test_scope_regression.py` (failing: `bones.errors` and `bones.scope` do not exist). Next: `bones/errors.py` (Rejected with a `.rule` string, Conflict, Crash, PolicyInvalid) and the pytest/Hypothesis profile (fast profile for `make props`). (R2-R9)
- [ ] T17 [P0] (files and scripts done 2026-11-30; NOT yet seen firing in the IDE Hooks panel except the shell guard, so left open) Hooks per `docs/KIRO_HOOKS.md`, created in the IDE Hooks panel and tested in its Test panel (owner decision: hooks are cheap and part of what the judges score). Order: (a) first, before T1: hook 3 shell guard and hook 4 secret scan; (b) from day one: hook 6 Stop hook that appends the dated entry to `docs/BUILD_LOG.md`; (c) once tests exist (after T2): hooks 1 and 2 (test-running, property-count guard) and hook 5 (`make test` after each task). Record in `docs/BUILD_LOG.md` what each hook caught or missed, including "nothing".
- [x] T1 [P0] (done 2026-11-30) `actions.py`: typed actions, JSON schema, control (primary) and risk badge per action; reject unknown ops/fields; max actions. Property P9. (R1, R10, R16)
- [x] T2 [P0] (done 2026-11-30) `platform.py` and `scope.py`: `Scope(root, mode)` with `fdwalk` and `kernel` modes, startup probe (Linux, x86_64/aarch64, openat2, renameat2), rename modes. Make `tests/unit/test_scope_regression.py` pass in both modes with no test weakened; add the race test (a thread swaps a directory for a symlink while resolving) and Property P3. (R2, R22)
- [ ] T3 [P0] `fsstate.py` + `simulate.py`: E1-E3 snapshots (deep), simulator with umask injection. Property P2 including adversarial paths so simulator and executor are tested on the same escape cases. (R3)
- [ ] T4 [P0] FIRST write the canonical journal-entry serialisation into design.md (field order, UTF-8 JSON, separators, how the previous hash is included), then `ioops.py` and `journal.py`: all disk effects through `Ops`; on-disk JSONL journal, fsync, hash chain, `verify_journal`, scope and rename mode recorded per entry. Property P8. (R5, R13, R22)
- [ ] T5 [P0] `vault.py`: content-kept trash, capacity check, retention setting, orphan cleanup. (R12)
- [ ] T6 [P0] `engine.py`: validate -> simulate -> apply -> record; undo with conflict policy, folder-mtime restore, E3 verification with achieved level reported, undo idempotent, LIFO undo rule. Properties P1, P6, P7, P18. (R4-R9, R14, R29)
- [ ] T7 [P0] Crash recovery incl. orphaned half-written vault copies; random crash points. Property P5. (R6, R24)
- [ ] T7b [P1, conditional: only after T7 is green and only if time remains; owner decision 2026-11-30] `CrashSimOps` disk model and exhaustive crash points for plans up to 3 actions; results labelled "against our disk model, not real hardware". Property P15. (R24)
- [ ] T8 [P0] Atomic plans. Property P4. (R4)
- [ ] T9 [P0] `summary.py`: grouped summaries and confirmation thresholds. (R11)
- [ ] T12 [P0] `planners.py`: Planner interface, RuleBasedOrganizer (by type and date), EvilPlanner with an evil corpus (hostile names, lookalikes, path tricks, oversized plans). Property P14. (R18)
- [ ] T15 [P0] `fuzz.py` CLI: `python -m bones.fuzz --trials N --seed S --out FILE` (the Makefile passes both `--seed` and `--out`; the seed, command and commit are written into the scorecard) -> JSON scorecard (E1/E2/E3 counts, recovery, conflicts, escapes in both scope modes, parity, crash-model results, commit invariants once T10 exists). Numbers must come from the run. (proof)
- [ ] T19 [P0] Mutation testing: `tests/mutation/` with 5-8 planted bugs and `make mutants`; killed/total goes into the scorecard; every survivor is reported as a test gap. (R25)
- [ ] T18 [P0] Update `docs/CONTRACT.md`, `docs/REAL_VS_SIMULATED.md` and `docs/BUILD_LOG.md` from real results; replace every "earlier prototype" number with a number from a run in this repo, or remove it. (honesty)

## P1
- [ ] T10 [CUT 2026-11-30: Second Chance is cut; not built, not claimed] `commit.py`: StagedCommit state machine, injectable clock, provider port (`stage(payload, key)`, `commit(ref, amount)`, `cancel(ref)`, `refund(ref, amount)`, `status(ref)`), idempotency. Property P10. (R15, R21)
- [ ] T11a [P1] `ed25519.py`: pure-Python RFC 8032 Ed25519; the RFC test vectors are part of the tests; cross-check against `cryptography` when it is installed. State the non-constant-time caveat. (R17)
- [ ] T11 [P1] `policy.py`: Ed25519-signed policy with a pinned public key; private key in a mode-0600 file outside the repo. Property P12. (R17)
- [ ] T14 [P1] `timeline.py`. (R20)
- [ ] T20 [P1] `manifest.py`: canonical manifest, one SHA-256 state root, `stat` and `deep` modes, caps, hash cache. Property P17. Document the `stat` mode limit beside the numbers. (R23)
- [ ] T21 [P1] `linter.py`: rules L1 blast radius, L2 never-touch globs, L3 must-exist paths. (R26)
- [ ] T22 [P1] `approval.py`: plan hash, HMAC single-use expiring tokens, state-root check, nonce recorded in the journal. Property P16. (R27)
- [ ] T23 [P1] `receipts.py` with hash chain; the receipt also stores the journal head hash and entry count so `verify_journal` can detect removal of the last entries (only if time remains; otherwise tail truncation stays a documented limit); Ed25519 signature if time allows; `scripts/verify_receipt.py` standalone and tested against the same vectors. (R28)
- [ ] T16 [P1] `mcp/bones_mcp.py` as a separate process with an agent credential: tools `validate_plan`, `simulate_plan`, `verify_journal`, `run_fuzz`, `contract_status` (which of R1-R29 have passing tests). Tests: no approval tool in the tool list; the agent credential gets 403 on the approve route; Origin and CSRF checks on the human listener. (R27)

## P2
- [ ] T13 [P2] `masking.py`. Property P13. (R19)

## Cut (not built, not claimed)
Adapter conformance kit; SQLite adapter; selective undo (older plans are refused, R29); second restore path (snapshot fallback); Merkle tree; Second Chance and the staged-commit machinery (T10, R15; cut 2026-11-30); the "third app" idea (registered external executors would weaken the closed schema of R1 and R10; dropped 2026-11-30).

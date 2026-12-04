# BONES contract: the Action Algebra and what "restored" means

> **Where the evidence comes from.** Every ✅ below names the tests in this repository that check it. Every number in this document is in the generated block of section 11, which `scripts/render_evidence.py` writes from `docs/scorecard.json` (`make fuzz`) and `docs/mutants.json` (`make mutants`), each with its command, seed and commit. A test fails if the block disagrees with those files. Nothing here comes from the earlier prototype (`_reference/`, git-ignored, design reference only): its numbers were removed, and the one prototype bug that mattered (a scope check that compared text prefixes) is in `docs/KNOWN_SEED_ISSUES.md` and now has regression tests.

Legend: ✅ checked by tests in this repository (named) · 🟡 designed, not built or not tested yet · ⛔ not representable (the closed schema cannot express it) · ➖ not claimed

Two separate axes describe every action (R16): the **control** (JOURNAL_UNDO, STAGED_COMMIT, HARD_GATE) drives behavior and is the primary field; the **risk badge** (FULLY_REVERSIBLE, PARTIALLY_REVERSIBLE, NO_UNDO) is what the UI shows the user. A pending payment is PARTIALLY_REVERSIBLE; after capture it is NO_UNDO and only a refund exists. A refund is a new action, never called "undo".

## 1. State and what "restored" means
BONES compares file-system states at three levels. Each level includes the one before.
| Level | What must be identical | Status |
|---|---|---|
| E1 | Same set of paths; same kind (file, folder, symlink); same bytes; same symlink targets | ✅ `test_fsstate.py`, P1 |
| E2 | E1 + permission bits | ✅ `test_fsstate.py`, P1, P2 |
| E3 | E2 + modification times (nanoseconds) of files and folders, including the scope root | ✅ P1 (`test_engine_properties.py`), `make fuzz` `clean` check |
| Not promised | Owner/group, ACLs, extended attributes, access time, change time (ctime), creation time, inode numbers, hard-link identity | ➖ |

- ctime cannot be set from user space, so "byte-identical disk image" is **never** claimed. The claim is E3.
- Moving or creating anything changes the parent folder's modification time, so restoring folder times is part of the contract. The journal records those times before the change (`test_engine.py::test_intent_carries_touched_folder_mtimes_and_the_vault_id`), and the planted bug "undo forgets folder times" (M1, section 11) is killed by the tests.
- The guarantee holds when nothing outside BONES changed the affected objects between the plan and the undo. If something did, see section 6: detect, refuse, preserve.

## 2. The closed Action Algebra
The plan is JSON validated against a closed schema (`bones/actions.py`: `action_schema()`, `plan_schema()`). Unknown operations, extra fields, wrong modes, empty plans, more than 500 actions, and attempts to name a `control` or `risk_badge` are rejected. ✅ `test_actions.py`, P9 (`test_p9_schema_rejects_ops_outside_the_set.py`), P14 (`test_p14_evil_planner.py`).
| Action | Parameters | Preconditions | Effect | Inverse | Control | Risk badge | Status |
|---|---|---|---|---|---|---|---|
| `move` (also covers rename: same parent) | src, dst | src exists; dst absent; parent(dst) is a folder; dst not inside src; both inside scope | rename | rename back, only if the moved object is unchanged | JOURNAL_UNDO | FULLY_REVERSIBLE | ✅ `test_simulate.py`, `test_engine.py` |
| `mkdir` | path | path absent; parent is a folder | create folder | remove it, only if empty | JOURNAL_UNDO | FULLY_REVERSIBLE | ✅ |
| `trash` | path | exists; not the scope root | copy into the runtime's own vault, then remove the original | restore from vault, only if the path is free | JOURNAL_UNDO | FULLY_REVERSIBLE while the vault is intact | ✅ `test_vault.py` |
| `copy` (files) | src, dst | src is a regular file; dst absent; parent is a folder | copy with metadata | delete the copy, only if unchanged | JOURNAL_UNDO | FULLY_REVERSIBLE | ✅ |
| `chmod` | path, mode ∈ {0600, 0644, 0755} | regular file | set mode (old mode saved before) | restore old mode | JOURNAL_UNDO | FULLY_REVERSIBLE | ✅ |
| `copy` (folders), `restore_from_trash` (user invoked) | | | | | JOURNAL_UNDO | FULLY_REVERSIBLE | 🟡 not in v1 |
| Staged payment (Second Chance): authorize, hold, capture | payee, amount, currency, hold window | within the signed policy limits | authorize now, capture after the cancel window | void before capture; after capture only a separate refund | STAGED_COMMIT | PARTIALLY_REVERSIBLE while pending, NO_UNDO after capture | ✅ the state machine in `bones/commit.py` (`test_staged_commit.py`, P10, P11, `make fuzz` `commit` check, which uses a test double provider); ✅ the app `apps/second_chance/` with a SIMULATED provider (`test_sc_*.py`, `test_sc_payments_random_lives.py`, `tests/e2e/test_sc_browser.py`). The provider is a model of one, not a real one |
| permanent delete, network write, arbitrary shell, GUI clicking | | | | | HARD_GATE | not expressible | ⛔ not in the schema; the evil-planner corpus tries them (P14, `make fuzz` `escape`) |

Plan risk badge = the worst badge among its actions. A NO_UNDO or PARTIALLY_REVERSIBLE action is labelled in the plan view.

**Out of scope for v1 (not in the schema, so they are ⛔ for now):** `change_setting`, `launch_app`, `install_package`. They cannot be restored to E3 and `install_package` needs network access.

## 3. Plan validation (before anything is shown as approvable)
1. Schema validation (closed set, no extra fields, at most 500 actions). ✅ P9.
2. Scope: every path must resolve (including through symlinks) inside the approved root, component by component and never by a text prefix. Two implementations: `kernel` (openat2 with RESOLVE_BENEATH, when the machine supports it) and `fdwalk` (directory descriptors). ✅ P3 (`test_p3_scope_escape_never_mutates.py`), `test_scope_behaviour.py`, `test_scope_regression.py` (the sibling-prefix case `tree` vs `tree2`), `test_scope_race.py`, `make fuzz` `escape`.
3. Protected paths: the paths the signed policy lists are refused by the simulator and checked again at execution; the state folder (journal, vault, receipts) must lie outside the scope. ✅ `test_protected_paths.py`, `test_policy.py`, `test_engine.py`, P12.
4. Dry run on the simulator (section 4). Collisions between steps are caught here. ✅ P2.
5. Vault capacity: the bytes a plan would move into the vault must fit. ✅ `test_vault.py`, `test_engine.py`.
6. Size thresholds: more than N actions (default 10) shows a grouped view; more than M (default 50) needs extra confirmation. ✅ `test_summary.py`, `test_engine.py`.
7. Plan linter on the simulated final state: blast radius needs extra confirmation; never-touch globs and must-exist paths block approval. ✅ `test_linter.py` (R26).
8. Approval: a single-use, expiring token bound to the plan hash and the state root. ✅ `test_approval.py`, P16 (R27).

## 4. Dry-run simulator and parity
`simulate_plan(snapshot, plan)` predicts the state of a plan without touching the disk. ✅ P2: the simulator and the real executor agree on accept or reject at every step and on the final state (E2), including adversarial paths. `make fuzz` `clean` counts parity per trial (section 11).
- Limits: one local filesystem, three permission values, no hard links. Folder creation mode depends on the process umask, which the simulator takes as input.

## 5. Journal, execution order and crash recovery
Order for every action: (1) validate; (2) write the **intent** record including everything needed to reverse it (old mode, vault location, hashes of what is being touched, modification times of folders that will change); (3) perform the change; (4) record the resulting hash; (5) mark **done**. ✅ `test_journal.py`, `test_engine.py`; the planted bug "intent written after the effect" (M2) is killed.
- The journal is a JSONL file with fsync, a hash chain (each record includes the previous hash) and a head anchor (`journal.head`). ✅ `test_journal.py`, P8.
- A crash between (2) and (5) leaves one unfinished step. On restart, before any new plan is accepted, the engine decides whether the change took effect, makes the journal consistent, and removes orphan vault copies and stray temporary files. ✅ `test_recovery.py`, `test_vault.py`, P5 (crash at a random disk operation), P15 (crash at every disk operation of every plan from a fixed generator; slow, so it runs in `make test-all` and `make test-disk`, not in `make test-fast`), `make fuzz` `crash`.
- **All crash results are against our disk model, not real hardware** (`bones/crashsim.py`: journal bytes after the last fsync may be kept, dropped or cut mid-record; other files may be kept, truncated or absent). Reordered writes, torn sectors and lost directory entries are outside the model. ➖
- Found by test, earlier build: recording the old permission after the change made recovery impossible for a no-op change. Inverse information is written first.

## 6. Undo and conflicts
- Undo walks the journal backwards. Before reversing a step it checks that the object still matches what BONES left (hash of the file or folder tree). ✅ `test_engine.py`
- If someone edited an object after the plan, undo stops at that step, reports which step and why, and keeps the edit. ✅ P6, `make fuzz` `conflict`; the planted bug "undo overwrites the user's edit" (M4) is killed.
- A "skip conflicting steps and continue" mode does not exist. 🟡 If added, it must say clearly what remains unrestored.
- A second undo changes nothing. ✅ P7; planted bug M8 is killed.
- A plan is atomic: if step *k* fails, the earlier steps are undone and the state returns to E3. ✅ P4, `test_atomic_plans.py`; planted bug M7 is killed.
- After undo, the engine re-reads the state and reports per-step results. It never reports full restoration unless verification passed (`UndoResult.fully_restored`). ✅ `test_engine.py`, `test_engine_edge_cases.py`.

## 7. Receipts and policy signatures
- After a plan (applied, aborted or failed): plan id, intent text, planner, status, scope mode, rename mode, state roots before and after, the hash of the approval nonce, each step with before and after hashes, the journal head and record count, the previous receipt's hash, its own hash and an Ed25519 signature over that hash. ✅ `test_receipts.py` (R28). Refused plans and undo write no receipt; recovery writes none for a plan a crash cut off.
- `scripts/verify_receipt.py` checks a chain with the standard library only, with its own copy of Ed25519, tested against the RFC 8032 vectors and against a second implementation. ✅ `test_receipts.py`, `test_ed25519.py`
- Policies are signed with Ed25519 and refused when unsigned or modified. ✅ `test_policy.py`, P12 (R17).
- **Tamper-evident, not tamper-proof.** Whoever holds the signing key can sign more. A hash chain cannot show that receipts were cut off its end unless the reader knows how many to expect (`--expect N`).

## 8. Model interface
- A planner outputs a plan in the schema, nothing else; unknown fields or actions are rejected before anything runs. ✅ P9, P14.
- A planner that uses a model is shown the goal and the listing with emails, phone numbers, Luhn-valid card numbers, IP addresses and API-key patterns masked, and never sees file contents unless the person names those files in a consent. Masked names in the plan are mapped back to real paths only when exactly one entry matches. ✅ `test_masking.py`, P13 (R19). This is a pattern filter, not a promise that no personal data is left (names, street addresses and spelled-out numbers pass through), and it hides many long numbers that are not cards.
- No language model is connected yet. What is tested is what a planner is shown. The built-in planners are rule-based (`RuleBasedOrganizer` for files, `PaymentIntentPlanner` for payments: keywords, not language understanding). ➖
- The safety guarantees (sections 1 to 6) hold with **any** planner, including a wrong or malicious one: the rules sit in the engine, not in the planner. ✅ P14, `make fuzz` `escape`.
- The MCP server (`mcp/bones_mcp.py`) gives Kiro five read-only tools. It has no approval, apply or undo tool. ✅ `test_mcp_server.py`, `test_verifier_tools.py`, `test_access.py` (R27).

## 9. Acceptance criteria for the Kiro spec (EARS)
1. WHEN a plan is submitted THEN the system SHALL reject any action outside the closed schema before reading or changing state.
2. WHEN any path resolves outside the approved scope THEN the system SHALL reject the whole plan and change nothing.
3. WHEN a plan is previewed THEN the system SHALL predict the resulting state without touching the disk, AND after execution the real state SHALL equal the prediction at E2.
4. IF a precondition fails during execution THEN the system SHALL undo the steps already executed in that plan and report the failing step.
5. WHEN an action is about to change state THEN the system SHALL durably record intent and reversal information first.
6. IF the application stops during a plan THEN on restart the system SHALL decide whether the last step took effect and make the journal consistent before accepting new plans.
7. WHEN undo is requested AND current state matches what the plan left THEN the system SHALL restore E3 and verify it.
8. IF an object changed since the plan THEN the system SHALL refuse to undo that step, preserve the change and report it.
9. WHEN undo finishes THEN the system SHALL report per-step results and SHALL NOT claim full restoration unless verification passed.
10. The system SHALL NOT execute free-form commands, network writes or permanent deletion.
11. WHEN a plan has more than N actions THEN the view SHALL show grouped counts by action and risk and require extra confirmation above M.
12. IF the vault lacks capacity THEN the system SHALL reject the plan.
13. Journal entries SHALL be hash-chained and verification SHALL detect any modification.
14. Undo SHALL be idempotent.

Each criterion is a property-based or unit test, and the runtime-level ones are also exercised by `make fuzz`. Where each is tested:
| # | Where it is tested in this repository |
|---|---|
| 1 | P9 `test_p9_schema_rejects_ops_outside_the_set.py`, `test_actions.py` |
| 2 | P3 `test_p3_scope_escape_never_mutates.py`, `test_scope_*.py`, `test_protected_paths.py`, `make fuzz` `escape` |
| 3 | P2 `test_p2_simulator_executor_parity.py`, `test_simulate.py`, `make fuzz` `clean` |
| 4 | P4 `test_p4_failed_plan_rolls_back.py`, `test_atomic_plans.py` |
| 5 | `test_journal.py`, `test_engine.py`, P5; planted bug M2 |
| 6 | P5 `test_p5_crash_then_recover_then_undo.py`, P15 `test_p15_exhaustive_crash_points.py`, `test_recovery.py`, `make fuzz` `crash` (disk model) |
| 7 | P1 `test_engine_properties.py`, `make fuzz` `clean` |
| 8 | P6 `test_engine_properties.py`, `make fuzz` `conflict`; planted bug M4 |
| 9 | `test_engine.py`, `test_engine_edge_cases.py` (`fully_restored`) |
| 10 | P9, P14 `test_p14_evil_planner.py` (66 attacks in `EVIL_CORPUS`: see `bones/planners.py`) |
| 11 | `test_summary.py`, `test_engine.py` |
| 12 | `test_vault.py`, `test_engine.py` |
| 13 | P8 `test_p8_journal_tamper_is_detected.py`, `test_journal.py`, `make fuzz` `tamper` |
| 14 | P7 `test_engine_properties.py`; planted bug M8 |

## 10. Outside the guarantee (state these in the submission)
- **Platform:** Linux only. Concurrent changes by other programs during a plan; another user or process writing into the folder; cross-filesystem moves; case-insensitive or normalizing filesystems (macOS, Windows); hard links, extended attributes, ACLs, ownership; very large files and vault space; removable media; sandboxed packages that cannot reach the files. Voice, screen capture and desktop packaging are not part of this contract.
- **Testing:** random testing is evidence, not proof (small worlds of about 16 entries, depth 3). Crash results are against our disk model. The planted bugs are hand-written. `make test-disk` (the same suite on the real disk) is a separate final gate.
- **Journal:** hash-chained with a head anchor, so a modified, reordered, removed or truncated record is detected. Not detected: anyone who can write BOTH the journal and its anchor can rewrite the history and recompute every hash; a crash between a record and its anchor leaves one record unanchored, and a forged record appended in that state passes as `unanchored=1`. Tamper-evident against accidental damage and naive edits, not tamper-proof against the machine's own user.
- **Approval (R27):** a local process running as the same OS user could read the approver's secret from memory; this is not claimed to be prevented. The HTTP approve route is wired in each app and tested there; `bones/access.py` holds the rules.
- **Masking (R19):** a filter for common shapes. It does not recognise names or addresses, and its card check treats any valid 13 to 19 digit window as a card.
- **Receipts:** a chain cannot show that its last receipts were cut off unless the reader says how many to expect.

## 11. Evidence
<!-- evidence:begin (generated by scripts/render_evidence.py from docs/scorecard.json and docs/mutants.json; do not edit by hand) -->
### Evidence from this repository's own runs

Proof harness: `python -m bones.fuzz --trials 300 --seed 20261127 --out docs/scorecard.json` (seed 20261127, 300 random worlds per check and scope mode), commit `c1c3bef28051` (clean tree), Python 3.10.12 on linux/x86_64, scope modes fdwalk, kernel, run at 2026-12-03T18:02:06Z.

| Check | Scope mode | Trials | Passed | Failed | Skipped |
|---|---|---|---|---|---|
| clean | fdwalk | 300 | 300 | 0 | 0 |
| clean | kernel | 300 | 300 | 0 | 0 |
| commit | any | 300 | 300 | 0 | 0 |
| conflict | fdwalk | 300 | 188 | 0 | 112 |
| conflict | kernel | 300 | 188 | 0 | 112 |
| crash | fdwalk | 300 | 300 | 0 | 0 |
| crash | kernel | 300 | 300 | 0 | 0 |
| escape | fdwalk | 300 | 300 | 0 | 0 |
| escape | kernel | 300 | 300 | 0 | 0 |
| tamper | fdwalk | 300 | 300 | 0 | 0 |
| tamper | kernel | 300 | 300 | 0 | 0 |

Total: 3300 trials: 3076 passed, 0 failed, 224 skipped. RESULT: all checks passed.
A skipped trial is one where the random world had nothing the check could act on (for example no file for the user to edit); it is not counted as a pass.
Crash trials run against our disk model, not real hardware.

What each check does: see the header of `bones/fuzz.py`. Limits stated by the harness itself:
- This is random testing on small worlds (about 16 entries, depth 3): a clean scorecard is evidence, not a proof.
- Crash results are against our disk model, not real hardware: no reordered writes, torn sectors or lost directory entries.
- Not covered: concurrent writers, very large trees, special files, ACLs and ownership, and failures injected into single effects.
- The staged-commit check uses a test double provider, not the apps' simulated provider.

Planted bugs: `python tests/mutation/run_mutants.py`, commit `c1c3bef28051` (clean tree), run at 2026-12-03T18:01:30Z: killed 8 of 8.

| id | planted bug | result | the proof harness also sees it |
|---|---|---|---|
| M1 | undo does not restore folder modification times | killed | yes |
| M2 | the intent record is written after the effect instead of before the effect | killed | no |
| M3 | the check that the state folder is outside the scope compares text prefixes instead of path components | killed | no |
| M4 | undo does not check whether the file changed since the plan ran (it overwrites the user's edit) | killed | yes |
| M5 | the simulator ignores 'the destination already exists' for a move | killed | no |
| M6 | the journal's record hash leaves out the previous record's hash | killed | no |
| M7 | an atomic plan does not roll back when a step fails | killed | no |
| M8 | a second undo is not a no-op (undone plans are undone again) | killed | no |

The other mutation runners in `tests/mutation/` hold 222 more planted bugs, counted from their source files. Each one runs against its own test files, not the whole suite, and the bugs are hand-written: killed bugs show these were noticed, not that every bug would be.
<!-- evidence:end -->
